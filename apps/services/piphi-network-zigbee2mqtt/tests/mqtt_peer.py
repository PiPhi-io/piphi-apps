from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from piphi_network_zigbee2mqtt.commissioning import RemovalIntent


@dataclass
class SimulatedMessage:
    topic: str
    payload: bytes
    retain: bool = False


class DeterministicMqttBroker:
    """In-memory MQTT peer for offline tests."""

    def __init__(self) -> None:
        self.clients: list[DeterministicMqttClient] = []
        self.retained: dict[str, bytes] = {}
        self.published: list[SimulatedMessage] = []
        self.online = True

    def emit(self, topic: str, payload: Any, *, retain: bool = False) -> None:
        encoded = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        message = SimulatedMessage(topic, encoded, retain)
        self.published.append(message)
        if retain:
            self.retained[topic] = encoded
        for client in list(self.clients):
            client._deliver(message)

    def disconnect_all(self, reason_code: int = 1) -> None:
        self.online = False
        for client in list(self.clients):
            if callable(client.on_disconnect):
                client.on_disconnect(client, None, None, reason_code, None)


class DeterministicMqttClient:
    def __init__(self, broker: DeterministicMqttBroker, *_args: Any, **_kwargs: Any) -> None:
        self.broker = broker
        self.subscriptions: set[str] = set()
        self.on_connect = None
        self.on_disconnect = None
        self.on_message = None
        self.on_subscribe = None
        self.credentials: tuple[str, str | None] | None = None

    def username_pw_set(self, user: str, password: str | None = None) -> None:
        self.credentials = (user, password)

    def tls_set(self, **_kwargs: Any) -> None:
        return None

    def reconnect_delay_set(self, **_kwargs: Any) -> None:
        return None

    def max_queued_messages_set(self, _value: int) -> None:
        return None

    def max_inflight_messages_set(self, _value: int) -> None:
        return None

    def connect(self, *_args: Any, **_kwargs: Any) -> int:
        if not self.broker.online:
            raise OSError("simulated broker offline")
        self.broker.clients.append(self)
        return 0

    connect_async = connect

    def loop_start(self) -> None:
        if callable(self.on_connect):
            self.on_connect(self, None, None, 0, None)

    def loop_stop(self) -> None:
        return None

    def disconnect(self) -> None:
        if self in self.broker.clients:
            self.broker.clients.remove(self)

    def subscribe(self, topic: str):
        self.subscriptions.add(topic)
        if callable(self.on_subscribe):
            self.on_subscribe(self, None, 1, [0], None)
        for retained_topic, payload in self.broker.retained.items():
            if _matches(topic, retained_topic):
                self._deliver(SimulatedMessage(retained_topic, payload, True))
        return (0, 1)

    def publish(self, topic: str, payload: str, **kwargs: Any):
        self.broker.emit(topic, payload.encode("utf-8"), retain=bool(kwargs.get("retain")))
        return SimpleNamespace(rc=0, wait_for_publish=lambda timeout=None: True, is_published=lambda: True)

    def _deliver(self, message: SimulatedMessage) -> None:
        if callable(self.on_message) and any(_matches(pattern, message.topic) for pattern in self.subscriptions):
            self.on_message(self, None, message)


class DeterministicMqttModule:
    CallbackAPIVersion = SimpleNamespace(VERSION2=2)

    def __init__(self, broker: DeterministicMqttBroker | None = None) -> None:
        self.broker = broker or DeterministicMqttBroker()

    def Client(self, *_args: Any, **_kwargs: Any) -> DeterministicMqttClient:
        return DeterministicMqttClient(self.broker)


def _matches(pattern: str, topic: str) -> bool:
    return pattern == topic or (pattern.endswith("/#") and topic.startswith(pattern[:-1]))


async def simulate_device_remove(
    *, broker: DeterministicMqttBroker, ledger: Path, operation_id: str, base_topic: str,
    bridge_id: str, config_id: str, ieee: str, generation: int,
    current_binding: Callable[[], tuple[str, str, str, int] | None],
    timeout_seconds: float = 1.0,
) -> str:
    """Offline only. The supplied binding lookup is a fixture, not authorization."""
    if (
        not isinstance(broker, DeterministicMqttBroker)
        or not all(value.strip() for value in (operation_id, bridge_id, config_id, base_topic))
        or not re.fullmatch(r"0x[0-9a-f]{16}", ieee)
        or type(generation) is not int or generation < 1
    ):
        raise ValueError("Invalid simulated removal binding")
    intent = RemovalIntent(operation_id, str(uuid.uuid4()), base_topic, bridge_id, config_id,
                           ieee, generation)

    def still_current() -> bool:
        return current_binding() == intent.binding

    if not still_current():
        return "stale"
    existing = await asyncio.to_thread(intent.reserve, ledger)
    if existing:
        return existing if still_current() else "stale"
    # The runtime client rejects removal unconditionally. Exercise the ledger
    # against the in-memory broker without a path to any transport loader.
    client = DeterministicMqttClient(broker)
    topic = f"{base_topic}/bridge/response/device/remove"
    receipt = asyncio.get_running_loop().create_future()

    def receive(_client, _userdata, message):
        if receipt.done() or message.retain or message.topic != topic:
            return
        try:
            response = json.loads(message.payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if (
            isinstance(response, dict)
            and response.get("transaction") == intent.transaction_id
            and response.get("status") in ("ok", "error")
            and isinstance(response.get("data"), dict)
            and _matches_removal_response(response, ieee)
        ):
            receipt.set_result(response)

    try:
        client.connect()
        client.subscribe(topic)
        if not still_current():
            return "stale"
        client.on_message = receive
        client.publish(
            f"{base_topic}/bridge/request/device/remove",
            json.dumps({"id": ieee, "transaction": intent.transaction_id}),
        )
        response = await asyncio.wait_for(receipt, timeout_seconds)
    except (OSError, TimeoutError):
        return "pending" if still_current() else "stale"
    finally:
        client.disconnect()
    if not still_current():
        return "stale"
    return intent.record_response(ledger, bridge_ok=response["status"] == "ok")


def _matches_removal_response(response: dict[str, Any], ieee: str) -> bool:
    # Zigbee2MQTT 2.14.3 Bridge.removeEntity / utils.getResponse.
    data = response["data"]
    if response["status"] == "error":
        return data == {} and isinstance(response.get("error"), str) and bool(response["error"])
    return (
        "error" not in response
        and data.get("id") == ieee
        and all(data.get(flag) is False for flag in ("force", "block", "keep_config", "clear_cache"))
    )
