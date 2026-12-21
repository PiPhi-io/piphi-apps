from __future__ import annotations

import asyncio
import json
import math
import re
import threading
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote, urlparse

from .settings import DEFAULT_MQTT_BASE_TOPIC
from .zigbee_devices import (
    entities_from_entry,
    normalize_device_id,
    normalize_ieee_address,
    valid_device_name,
)

MAX_OBSERVATION_AGE = timedelta(minutes=5)
REPORT_CLOCKS = ("last_seen", "last_seen_at", "observed_at", "timestamp", "measured_at")
NUMERIC_METRICS = {
    "temperature_c", "humidity_percent", "pressure_hpa", "illuminance_lux",
    "battery_percent", "brightness_percent", "color_temperature_mired",
    "current_a", "energy_kwh", "linkquality", "position_percent", "power_w", "voltage_v",
}

STATE_FIELDS = {
    "action": "action",
    "availability": "availability",
    "battery_percent": "battery",
    "battery_low": "battery_low",
    "brightness_percent": "brightness",
    "carbon_monoxide": "carbon_monoxide",
    "color_temperature_mired": "color_temp",
    "contact_open": "contact",
    "current_a": "current",
    "energy_kwh": "energy",
    "gas": "gas",
    "humidity_percent": "humidity",
    "illuminance_lux": "illuminance",
    "linkquality": "linkquality",
    "occupancy": "occupancy",
    "position_percent": "position",
    "power_w": "power",
    "pressure_hpa": "pressure",
    "smoke": "smoke",
    "state": "state",
    "tamper": "tamper",
    "temperature_c": "temperature",
    "voltage_v": "voltage",
    "water_leak": "water_leak",
}


class ZigbeeMqttError(RuntimeError):
    pass


@dataclass(frozen=True)
class ZigbeeMqttSubscription:
    topic: str
    config_id: str
    device_id: str
    kind: str = "state"


class ZigbeeMqttClient:
    def __init__(
        self,
        *,
        server: str,
        timeout_seconds: float = 5.0,
        mqtt_module: Any | None = None,
    ) -> None:
        self.server = server
        self.timeout_seconds = timeout_seconds
        self._mqtt_module = mqtt_module

    async def publish_json(self, topic: str, payload: dict[str, Any], *, dry_run: bool = False) -> dict[str, Any]:
        if dry_run:
            return {"ok": True, "status": "planned", "topic": topic, "payload": payload}
        return await asyncio.to_thread(self._publish_json_sync, topic=topic, payload=payload)

    async def read_json_topic(self, topic: str, *, dry_run: bool = False) -> dict[str, Any]:
        if dry_run:
            return {"ok": True, "status": "planned", "topic": topic, "payload": {}}
        payload = await asyncio.to_thread(self._read_json_topic_sync, topic=topic)
        return {"ok": True, "status": "ok", "topic": topic, "payload": payload}

    def _publish_json_sync(self, *, topic: str, payload: dict[str, Any]) -> dict[str, Any]:
        mqtt_module = self._mqtt_module or _load_paho_mqtt()
        client = _create_client(mqtt_module, client_id=f"piphi-zigbee-pub-{uuid.uuid4()}")
        _set_credentials(client, self.server)
        _configure_tls(client, self.server)
        host, port = parse_mqtt_endpoint(self.server)
        encoded_payload = json.dumps(payload, separators=(",", ":"))
        try:
            client.connect(host, port, keepalive=max(5, int(self.timeout_seconds)))
            client.loop_start()
            publish_info = client.publish(topic, encoded_payload)
            wait_for_publish = getattr(publish_info, "wait_for_publish", None)
            if callable(wait_for_publish):
                wait_for_publish(timeout=self.timeout_seconds)
            rc = getattr(publish_info, "rc", 0)
            if int(rc or 0) != 0:
                raise ZigbeeMqttError(f"MQTT publish failed with rc={rc}.")
            return {"ok": True, "status": "published", "topic": topic, "payload": payload}
        except ZigbeeMqttError:
            raise
        except Exception as exc:
            raise ZigbeeMqttError(str(exc)) from exc
        finally:
            _disconnect(client)

    def _read_json_topic_sync(self, *, topic: str) -> dict[str, Any]:
        mqtt_module = self._mqtt_module or _load_paho_mqtt()
        response_event = threading.Event()
        response_payload: dict[str, Any] = {}
        error: list[str] = []

        client = _create_client(mqtt_module, client_id=f"piphi-zigbee-read-{uuid.uuid4()}")
        _set_credentials(client, self.server)
        _configure_tls(client, self.server)

        def on_connect(client, _userdata, _flags, reason_code, _properties=None):
            if _reason_code_failed(reason_code):
                error.append(f"mqtt_connect_failed:{reason_code}")
                response_event.set()
                return
            client.subscribe(topic)

        def on_message(_client, _userdata, message):
            try:
                decoded = json.loads(message.payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                error.append(f"invalid_json_response:{exc}")
                response_event.set()
                return
            if not isinstance(decoded, dict):
                error.append("unexpected_response_shape")
                response_event.set()
                return
            response_payload.update(decoded)
            response_event.set()

        client.on_connect = on_connect
        client.on_message = on_message
        host, port = parse_mqtt_endpoint(self.server)
        try:
            client.connect(host, port, keepalive=max(5, int(self.timeout_seconds)))
            client.loop_start()
            if not response_event.wait(self.timeout_seconds):
                raise ZigbeeMqttError(f"Timed out waiting for retained {topic}.")
            if error:
                raise ZigbeeMqttError(error[-1])
            return response_payload
        except ZigbeeMqttError:
            raise
        except Exception as exc:
            raise ZigbeeMqttError(str(exc)) from exc
        finally:
            _disconnect(client)


class ZigbeeMqttSubscriber:
    def __init__(
        self,
        *,
        server: str,
        subscriptions: list[ZigbeeMqttSubscription],
        on_payload: Callable[[ZigbeeMqttSubscription, dict[str, Any]], None],
        mqtt_module: Any | None = None,
    ) -> None:
        self.server = server
        self.subscriptions = subscriptions
        self.on_payload = on_payload
        self._mqtt_module = mqtt_module
        self._client: Any | None = None
        self.status = "stopped"
        self.message: str | None = None
        self.started_at: datetime | None = None

    @property
    def topics(self) -> list[str]:
        return [subscription.topic for subscription in self.subscriptions]

    def start(self) -> None:
        if not self.subscriptions:
            self.status = "stopped"
            self.message = "no subscriptions"
            return
        mqtt_module = self._mqtt_module or _load_paho_mqtt()
        client = _create_client(mqtt_module, client_id=f"piphi-zigbee-sub-{uuid.uuid4()}")
        _set_credentials(client, self.server)
        _configure_tls(client, self.server)
        topic_map = {subscription.topic: subscription for subscription in self.subscriptions}

        def on_connect(client, _userdata, _flags, reason_code, _properties=None):
            if _reason_code_failed(reason_code):
                self.status = "error"
                self.message = f"mqtt_connect_failed:{reason_code}"
                return
            for topic in topic_map:
                client.subscribe(topic)
            self.status = "running"
            self.message = None

        def on_message(_client, _userdata, message):
            subscription = topic_map.get(str(message.topic))
            if subscription is None or getattr(message, "retain", False):
                return
            payload = decode_zigbee2mqtt_message(message.payload, kind=subscription.kind)
            if payload is None:
                return
            self.on_payload(subscription, payload)

        host, port = parse_mqtt_endpoint(self.server)
        try:
            client.on_connect = on_connect
            client.on_message = on_message
            reconnect_delay_set = getattr(client, "reconnect_delay_set", None)
            if callable(reconnect_delay_set):
                reconnect_delay_set(min_delay=1, max_delay=30)
            client.connect(host, port, keepalive=30)
            client.loop_start()
            self._client = client
            self.status = "starting"
            self.started_at = datetime.now(UTC)
        except Exception as exc:
            self.status = "error"
            self.message = str(exc)
            _disconnect(client)
            raise ZigbeeMqttError(str(exc)) from exc

    def stop(self) -> None:
        if self._client is not None:
            _disconnect(self._client)
        self._client = None
        self.status = "stopped"

    def snapshot(self) -> dict[str, Any]:
        return {
            "server": self.server,
            "status": self.status,
            "message": self.message,
            "topics": self.topics,
            "started_at": self.started_at.isoformat() if self.started_at else None,
        }


def command_to_mqtt(entry: dict[str, Any], command_name: str, params: dict[str, Any]) -> dict[str, Any]:
    topic = str(entry.get("mqtt_topic") or "").strip().rstrip("/")
    if not topic:
        raise ValueError("configured Zigbee device is missing mqtt_topic")
    if not valid_device_topic(entry):
        raise ValueError("Unsupported Zigbee device topic")
    if command_name == "refresh":
        return {"topic": f"{topic}/get", "payload": _refresh_payload(entry)}
    if command_name == "set_state":
        return {"topic": f"{topic}/set", "payload": {_command_property(entry, "state", params): _state_payload_value(params)}}
    if command_name == "set_brightness":
        return {"topic": f"{topic}/set", "payload": {_command_property(entry, "brightness_percent", params): _brightness_payload_value(params, entry)}}
    if command_name == "set_color_temperature":
        return {"topic": f"{topic}/set", "payload": {_command_property(entry, "color_temperature_mired", params): _color_temp_payload_value(params, entry)}}
    raise ValueError(f"unsupported Zigbee MQTT command: {command_name}")


@dataclass(frozen=True)
class SourceObservation:
    """One independently dated property. Never constructed from a merged MQTT snapshot."""
    property: str
    value: Any
    measured_at: str | int | float


def parse_source_time(value: Any) -> datetime | None:
    try:
        if type(value) in (int, float):
            return datetime.fromtimestamp(value / 1000 if value >= 10**12 else value, UTC)
        if isinstance(value, str) and re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:[0-5]\d)", value
        ):
            return datetime.fromisoformat(value).astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        return None
    return None


def matches_identity(report: dict, device_id: str | None, endpoint: str | None) -> bool:
    for identity in (report, report.get("device", {})):
        if not isinstance(identity, dict):
            return False
        for key in ("ieee_address", "ieeeAddress", "ieeeAddr", "ieee", "device_id"):
            if key in identity:
                try:
                    if normalize_ieee_address(identity[key]) != normalize_ieee_address(device_id):
                        return False
                except ValueError:
                    return False
        if "endpoint" in identity and (not endpoint or str(identity["endpoint"]) != endpoint):
            return False
    return True


def matches_entry(report: dict, entry: dict) -> bool:
    endpoint = None
    if "endpoint" in report:
        endpoint = str(report["endpoint"])
        exposes = entry.get("exposes") or []
        owners = {str(item.get("endpoint") or "") for item in exposes
                  if item.get("property") in report}
        if owners != {endpoint}:
            return False
    return matches_identity(report, entry["device_id"], endpoint)


def observation_metric(
    entry: dict[str, Any], sample: SourceObservation,
) -> tuple[str, str, Any] | None:
    """Resolve a single advertised property, never guess an endpoint from a suffix."""
    prop = sample.property
    if not prop or prop in REPORT_CLOCKS:
        return None
    exposes = entry.get("exposes") or []
    entities = entities_from_entry(entry)
    if exposes:
        matches = [item for item in exposes if item.get("property") == prop]
        if len(matches) != 1:
            return None
        item = matches[0]
        if (item.get("status") != "implemented" or not isinstance(item.get("access"), dict)
                or item["access"].get("published") is not True):
            return None
        capability = item.get("capability")
        owners = [e for e in entities if item in e["metadata"]["exposes"]]
        if len(owners) != 1:
            return None
        entity = owners[0]
        if sum(e["device_id"] == entity["device_id"] for e in entities) != 1:
            return None
    else:
        entity = entities[0]
        capability = next((key for key, field in STATE_FIELDS.items() if field == prop), None)
    if (not isinstance(capability, str) or capability not in STATE_FIELDS
            or capability == "availability" or capability not in entity["capabilities"]):
        return None
    raw = sample.value
    if capability in NUMERIC_METRICS and (
        type(raw) not in (float, int) or not -math.inf < raw < math.inf
    ):
        return None
    value = _normalize_state_value(capability, raw)
    if not isinstance(value, (bool, int, float, str)):
        return None
    return entity["device_id"], capability, value


def normalize_state_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Reject malformed reports before adding local receipt or availability evidence."""
    fields = {}
    for capability, prop in STATE_FIELDS.items():
        if prop in payload:
            value = _normalize_state_value(capability, payload[prop])
            if value is None:
                return {}
            fields[capability] = value
    if not fields:
        return {}
    received_at = datetime.now(UTC).isoformat()
    availability = fields.get("availability", True)
    return {
        **fields,
        "connected": availability,
        "availability": availability,
        "last_seen_at": received_at,
        "availability_updated_at": received_at,
        "availability_status": (
            "online" if availability is True else "offline" if availability is False else "unknown"
        ),
    }


def valid_device_topic(entry: dict[str, Any]) -> bool:
    base = str(entry.get("mqtt_base_topic") or DEFAULT_MQTT_BASE_TOPIC).strip("/")
    topic = str(entry.get("mqtt_topic") or "")
    prefix = f"{base}/"
    return (
        bool(base) and not any(char in base for char in "+#\0")
        and topic.startswith(prefix)
        and valid_device_name(topic[len(prefix):])
    )


def subscriptions_for_entry(entry: dict[str, Any]) -> list[ZigbeeMqttSubscription]:
    topic = str(entry.get("mqtt_topic") or "").strip().rstrip("/")
    config_id = str(entry.get("config_id") or entry.get("id") or "").strip()
    device_id = str(entry.get("device_id") or "").strip()
    if not topic or not config_id or not device_id or not valid_device_topic(entry):
        return []
    return [
        ZigbeeMqttSubscription(topic=topic, config_id=config_id, device_id=device_id, kind="state"),
        ZigbeeMqttSubscription(topic=f"{topic}/availability", config_id=config_id, device_id=device_id, kind="availability"),
    ]


def availability_value(payload: Any) -> Any:
    if isinstance(payload, dict):
        return payload.get("state", payload.get("availability", payload.get("status")))
    return payload


def decode_zigbee2mqtt_message(payload: bytes, *, kind: str) -> dict[str, Any] | None:
    text = payload.decode("utf-8", errors="replace").strip()
    if not text:
        return None
    if kind == "availability":
        try:
            decoded = json.loads(text)
        except ValueError:
            decoded = text
        return {"availability": availability_value(decoded)}
    try:
        decoded = json.loads(text)
    except ValueError:
        return None
    return decoded if isinstance(decoded, dict) else None


def parse_mqtt_endpoint(server: str) -> tuple[str, int]:
    token = str(server or "").strip()
    if not token:
        raise ValueError("MQTT server is required.")
    parsed = urlparse(token if "://" in token else f"mqtt://{token}")
    host = parsed.hostname
    if not host:
        raise ValueError(f"MQTT server is missing a host: {server}")
    if parsed.port:
        return host, parsed.port
    if parsed.scheme == "mqtts":
        return host, 8883
    if parsed.scheme in {"mqtt", ""}:
        return host, 1883
    raise ValueError(f"Unsupported MQTT scheme: {parsed.scheme}")


def _configure_tls(client: Any, server: str) -> None:
    parsed = urlparse(server if "://" in server else f"mqtt://{server}")
    if parsed.scheme != "mqtts":
        return
    tls_set = getattr(client, "tls_set", None)
    if not callable(tls_set):
        raise ZigbeeMqttError("MQTT client does not support certificate-verified TLS.")
    # Paho's default context uses the system trust store, verifies certificates,
    # and checks that the certificate matches the broker hostname.
    tls_set()


def _refresh_payload(entry: dict[str, Any]) -> dict[str, str]:
    readable_properties = _readable_expose_properties(entry)
    if readable_properties:
        return {property_name: "" for property_name in sorted(set(readable_properties))}
    capabilities = set(entry.get("capabilities") or [])
    readable_properties = [
        zigbee_property
        for capability, zigbee_property in STATE_FIELDS.items()
        if capability in capabilities and capability not in {"availability", "linkquality"}
    ]
    if not readable_properties:
        readable_properties = ["state"]
    return {property_name: "" for property_name in sorted(set(readable_properties))}


def _readable_expose_properties(entry: dict[str, Any]) -> list[str]:
    properties: list[str] = []
    for expose in entry.get("exposes") or []:
        if not isinstance(expose, dict):
            continue
        property_name = str(expose.get("property") or "").strip()
        if not property_name or property_name in {"availability", "linkquality"}:
            continue
        access = expose.get("access")
        if isinstance(access, dict) and access.get("get") is False:
            continue
        properties.append(property_name)
    return properties


def _state_payload_value(params: dict[str, Any]) -> str:
    raw_value = params.get("state", params.get("value", params.get("on")))
    if isinstance(raw_value, bool):
        return "ON" if raw_value else "OFF"
    token = str(raw_value or "").strip().upper()
    if token in {"ON", "OFF"}:
        return token
    raise ValueError("set_state requires state/value/on as ON, OFF, or a boolean")


def _brightness_payload_value(params: dict[str, Any], entry: dict[str, Any]) -> int:
    raw_value = params.get("brightness", params.get("brightness_percent", params.get("value")))
    if raw_value is None:
        raise ValueError("set_brightness requires brightness, brightness_percent, or value")
    value = float(raw_value)
    normalized = round(value * 254 / 100) if 0 <= value <= 100 and "brightness" not in params else round(value)
    return _bounded_expose_value(entry, "brightness_percent", normalized, default_min=0, default_max=254)


def _color_temp_payload_value(params: dict[str, Any], entry: dict[str, Any]) -> int:
    raw_value = params.get("color_temp", params.get("color_temperature_mired", params.get("value")))
    if raw_value is None:
        raise ValueError("set_color_temperature requires color_temp, color_temperature_mired, or value")
    return _bounded_expose_value(entry, "color_temperature_mired", round(float(raw_value)))


def _command_property(entry: dict[str, Any], capability: str, params: dict[str, Any]) -> str:
    endpoint = str(params.get("endpoint") or "").strip()
    exposes = entry.get("exposes") or []
    if not exposes and not endpoint:
        return STATE_FIELDS[capability]
    matches = [
        expose
        for expose in exposes
        if isinstance(expose, dict)
        and expose.get("capability") == capability
        and isinstance(expose.get("access"), dict)
        and expose["access"].get("set") is True
        and (not endpoint or str(expose.get("endpoint") or "").strip() == endpoint)
    ]
    if len(matches) != 1:
        raise ValueError(f"{capability} requires one explicit writable endpoint")
    prop = matches[0].get("property")
    owner = str(matches[0].get("endpoint") or "").strip()
    if (not isinstance(prop, str) or not prop.strip()
            or sum(item.get("property") == prop for item in exposes) != 1
            or any(other != owner and normalize_device_id(other) == normalize_device_id(owner)
                   for other in (str(item.get("endpoint") or "").strip() for item in exposes)
                   if owner and other)):
        raise ValueError(f"{capability} has an ambiguous endpoint property")
    return prop


def _bounded_expose_value(
    entry: dict[str, Any],
    capability: str,
    value: int,
    *,
    default_min: int | None = None,
    default_max: int | None = None,
) -> int:
    expose = next(
        (item for item in entry.get("exposes") or [] if isinstance(item, dict) and item.get("capability") == capability),
        {},
    )
    minimum = expose.get("min", default_min)
    maximum = expose.get("max", default_max)
    if minimum is not None and value < int(minimum):
        raise ValueError(f"{capability} must be at least {minimum}")
    if maximum is not None and value > int(maximum):
        raise ValueError(f"{capability} must be at most {maximum}")
    return value


def _normalize_state_value(capability: str, value: Any) -> Any:
    if not isinstance(value, (str, int, float)) or not str(value).strip():
        return None
    if capability in NUMERIC_METRICS:
        try:
            if isinstance(value, bool) or not math.isfinite(float(value)):
                return None
            if capability == "brightness_percent":
                return round(float(value) * 100 / 254)
        except (TypeError, ValueError, OverflowError):
            return None
        return value
    token = str(value).strip().lower()
    if capability == "contact_open":
        # Zigbee2MQTT's contact property means the magnetic contact is closed
        # when true. PiPhi exposes the inverse semantic: whether it is open.
        if token in {"true", "1", "closed", "on"}:
            return False
        if token in {"false", "0", "open", "off"}:
            return True
        return None
    if capability == "availability":
        if token in {"online", "true", "1", "available"}:
            return True
        if token in {"offline", "false", "0", "unavailable"}:
            return False
        return None
    if capability == "occupancy" and token in {"occupied", "unoccupied"}:
        return token == "occupied"
    if capability in {
        "battery_low",
        "carbon_monoxide",
        "gas",
        "occupancy",
        "smoke",
        "state",
        "tamper",
        "water_leak",
    }:
        if token in {"true", "1", "on"}:
            return True
        if token in {"false", "0", "off"}:
            return False
        return None
    return value


def _load_paho_mqtt():
    try:
        import paho.mqtt.client as mqtt
    except ImportError as exc:
        raise ZigbeeMqttError("paho-mqtt is required for Zigbee MQTT operations.") from exc
    return mqtt


def _create_client(mqtt_module: Any, *, client_id: str):
    callback_api_version = getattr(mqtt_module, "CallbackAPIVersion", None)
    if callback_api_version is not None:
        return mqtt_module.Client(callback_api_version.VERSION2, client_id=client_id)
    return mqtt_module.Client(client_id=client_id)


def _set_credentials(client: Any, server: str) -> None:
    parsed = urlparse(server if "://" in server else f"mqtt://{server}")
    if parsed.username:
        client.username_pw_set(unquote(parsed.username), unquote(parsed.password) if parsed.password else None)


def _reason_code_failed(reason_code: Any) -> bool:
    value = getattr(reason_code, "value", reason_code)
    try:
        return int(value) != 0
    except (TypeError, ValueError):
        return str(reason_code).lower() not in {"success", "0"}


def _disconnect(client: Any) -> None:
    with suppress(OSError, RuntimeError):
        client.loop_stop()
    with suppress(OSError, RuntimeError):
        client.disconnect()
