from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import ClassVar

import httpx
import pytest

from piphi_network_zigbee import state as runtime_state
from piphi_network_zigbee.main import app
from piphi_network_zigbee.mqtt_runtime import (
    ZigbeeMqttClient,
    ZigbeeMqttSubscription,
    command_to_mqtt,
    decode_zigbee2mqtt_message,
    normalize_state_payload,
)
from piphi_network_zigbee.routes import commands as command_routes
from piphi_network_zigbee.schemas import DeviceConfig
from piphi_network_zigbee.sidecar_client import SidecarMessageSubscriber


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("capability", "detected_event", "cleared_event", "severity"),
    (
        (
            "smoke",
            "zigbee.safety.smoke.detected",
            "zigbee.safety.smoke.cleared",
            "critical",
        ),
        (
            "carbon_monoxide",
            "zigbee.safety.carbon_monoxide.detected",
            "zigbee.safety.carbon_monoxide.cleared",
            "critical",
        ),
        (
            "water_leak",
            "zigbee.safety.leak.detected",
            "zigbee.safety.leak.cleared",
            "warning",
        ),
    ),
)
async def test_security_events_require_a_real_transition_and_deliver_to_core(
    monkeypatch,
    capability,
    detected_event,
    cleared_event,
    severity,
) -> None:
    config_id = f"security-{capability}"
    device_id = f"zigbee-{capability}"
    entry = {
        "config_id": config_id,
        "device_id": device_id,
        "integration_id": "piphi-network-zigbee",
    }
    subscription = ZigbeeMqttSubscription(
        topic=f"zigbee2mqtt/{device_id}",
        config_id=config_id,
        device_id=device_id,
    )
    deliveries: list[dict] = []
    monkeypatch.setattr(runtime_state, "schedule_event_delivery", lambda **kwargs: deliveries.append(kwargs))
    monkeypatch.setattr(runtime_state, "schedule_telemetry_delivery", lambda **kwargs: None)
    runtime_state.registry.set(config_id, entry)

    try:
        runtime_state._handle_mqtt_payload(subscription, {capability: False})
        runtime_state._handle_mqtt_payload(subscription, {capability: False})
        assert deliveries == []

        runtime_state._handle_mqtt_payload(subscription, {capability: True})
        runtime_state._handle_mqtt_payload(subscription, {capability: True})
        runtime_state._handle_mqtt_payload(subscription, {capability: False})

        assert [delivery["event_type"] for delivery in deliveries] == [
            detected_event,
            cleared_event,
        ]
        assert all(delivery["severity"] == severity for delivery in deliveries)
        assert all(delivery["device"]["device_id"] == device_id for delivery in deliveries)
        assert deliveries[0]["payload"] == {
            "capability": capability,
            "previous_value": False,
            "current_value": True,
        }
    finally:
        runtime_state.registry.remove(config_id)


def test_security_event_worker_delivers_from_an_mqtt_callback_thread(monkeypatch) -> None:
    deliveries: list[dict] = []

    async def fake_dispatch_event_delivery(**kwargs):
        deliveries.append(kwargs)
        return True

    monkeypatch.setattr(
        runtime_state,
        "dispatch_event_delivery",
        fake_dispatch_event_delivery,
    )
    runtime_state._deliver_security_event_from_thread(
        entry={
            "config_id": "threaded-smoke",
            "device_id": "zigbee-threaded-smoke",
            "integration_id": "piphi-network-zigbee",
        },
        event_type="zigbee.safety.smoke.detected",
        payload={
            "capability": "smoke",
            "previous_value": False,
            "current_value": True,
        },
        severity="critical",
    )

    assert len(deliveries) == 1
    assert deliveries[0]["event_type"] == "zigbee.safety.smoke.detected"
    assert deliveries[0]["severity"] == "critical"
    assert deliveries[0]["event_client"] is not runtime_state.event_client


class FakeMqttModule:
    instances: ClassVar[list[FakeMqttClient]] = []

    class Client:
        def __init__(self, client_id: str) -> None:
            self.client_id = client_id
            self.on_connect = None
            self.on_message = None
            self.published: list[tuple[str, str]] = []
            self.subscriptions: list[str] = []
            self.username: str | None = None
            self.password: str | None = None
            FakeMqttModule.instances.append(self)

        def username_pw_set(self, username: str, password: str | None) -> None:
            self.username = username
            self.password = password

        def tls_set(self) -> None:
            self.tls_enabled = True

        def connect(self, host: str, port: int, keepalive: int) -> None:
            self.host = host
            self.port = port
            self.keepalive = keepalive
            if self.on_connect:
                self.on_connect(self, None, None, 0)

        def loop_start(self) -> None:
            pass

        def loop_stop(self) -> None:
            pass

        def disconnect(self) -> None:
            pass

        def publish(self, topic: str, payload: str):
            self.published.append((topic, payload))
            return SimpleNamespace(rc=0, wait_for_publish=lambda timeout=None: None)

        def subscribe(self, topic: str) -> None:
            self.subscriptions.append(topic)
            payload = {"state": "ON", "brightness": 127, "temperature": 21.4}
            self.on_message(self, None, SimpleNamespace(payload=json.dumps(payload).encode("utf-8")))


FakeMqttClient = FakeMqttModule.Client


def test_command_to_mqtt_builds_zigbee2mqtt_payloads() -> None:
    entry = {
        "mqtt_topic": "zigbee2mqtt/kitchen_light",
        "capabilities": ["state", "brightness_percent"],
    }

    assert command_to_mqtt(entry, "set_state", {"on": True}) == {
        "topic": "zigbee2mqtt/kitchen_light/set",
        "payload": {"state": "ON"},
    }
    assert command_to_mqtt(entry, "set_brightness", {"brightness_percent": 50}) == {
        "topic": "zigbee2mqtt/kitchen_light/set",
        "payload": {"brightness": 127},
    }
    assert command_to_mqtt(entry, "refresh", {}) == {
        "topic": "zigbee2mqtt/kitchen_light/get",
        "payload": {"brightness": "", "state": ""},
    }


def test_refresh_command_uses_readable_expose_properties() -> None:
    entry = {
        "mqtt_topic": "zigbee2mqtt/environment_sensor",
        "capabilities": ["temperature_c", "humidity_percent"],
        "exposes": [
            {"property": "temperature", "access": {"published": True, "set": False, "get": True}},
            {"property": "humidity", "access": {"published": True, "set": False, "get": True}},
            {"property": "linkquality", "access": {"published": True, "set": False, "get": False}},
        ],
    }

    assert command_to_mqtt(entry, "refresh", {}) == {
        "topic": "zigbee2mqtt/environment_sensor/get",
        "payload": {"humidity": "", "temperature": ""},
    }


def test_same_writable_property_on_two_endpoints_is_not_addressable():
    entry = {"mqtt_topic": "zigbee2mqtt/switch", "exposes": [
        {"capability": "state", "property": "state", "endpoint": endpoint, "access": {"set": True}}
        for endpoint in ("left", "right")
    ]}
    with pytest.raises(ValueError):
        command_to_mqtt(entry, "set_state", {"endpoint": "left", "on": True})


def test_normalize_state_payload_maps_zigbee2mqtt_state() -> None:
    state = normalize_state_payload(
        {
            "state": "ON",
            "brightness": 254,
            "contact": False,
            "temperature": 19.5,
        }
    )

    assert state["connected"] is True
    assert state["state"] is True
    assert state["brightness_percent"] == 100
    assert state["contact_open"] is True
    assert state["temperature_c"] == 19.5


def test_normalize_contact_state_inverts_zigbee2mqtt_closed_semantic() -> None:
    assert normalize_state_payload({"contact": True})["contact_open"] is False
    assert normalize_state_payload({"contact": False})["contact_open"] is True
    assert normalize_state_payload({"contact": "closed"})["contact_open"] is False
    assert normalize_state_payload({"contact": "open"})["contact_open"] is True


def test_decode_availability_message() -> None:
    assert decode_zigbee2mqtt_message(b"online", kind="availability") == {"availability": "online"}
    assert decode_zigbee2mqtt_message(b'{"state":"offline"}', kind="availability") == {"availability": "offline"}


@pytest.mark.anyio
async def test_mqtt_client_publishes_and_reads_json() -> None:
    FakeMqttModule.instances.clear()
    client = ZigbeeMqttClient(
        server="mqtt://user:pass@broker.local:1884",
        mqtt_module=FakeMqttModule,
    )

    publish_result = await client.publish_json("zigbee2mqtt/light/set", {"state": "ON"})
    read_result = await client.read_json_topic("zigbee2mqtt/light")

    assert publish_result["ok"] is True
    assert read_result["payload"]["state"] == "ON"
    publish_client = FakeMqttModule.instances[0]
    assert publish_client.host == "broker.local"
    assert publish_client.port == 1884
    assert publish_client.username == "user"
    assert publish_client.password == "pass"
    assert publish_client.published == [("zigbee2mqtt/light/set", '{"state":"ON"}')]


@pytest.mark.anyio
async def test_mqtts_enables_certificate_verified_tls() -> None:
    FakeMqttModule.instances.clear()
    await ZigbeeMqttClient(
        server="mqtts://broker.local",
        mqtt_module=FakeMqttModule,
    ).publish_json("zigbee2mqtt/light/set", {"state": "ON"})

    client = FakeMqttModule.instances[0]
    assert client.port == 8883
    assert client.tls_enabled is True


@pytest.mark.anyio
async def test_command_route_publishes_zigbee2mqtt_dry_run() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        config_response = await client.post(
            "/config",
            json={
                "id": "test-kitchen-light",
                "friendly_name": "kitchen_light",
                "ieee_address": "0x00158d0000000001",
                "mqtt_server": "mqtt://broker.local:1883",
                "mqtt_base_topic": "zigbee2mqtt",
                "capabilities": ["state", "brightness_percent"],
                "control_enabled": True,
                "allowed_commands": ["set_state"],
                "exposes": [
                    {"capability": "state", "property": "state", "access": {"set": True}}
                ],
            },
        )
        command_response = await client.post(
            "/command",
            json={
                "command": "set_state",
                "target": {
                    "config_id": "test-kitchen-light",
                    "device_id": "0x00158d0000000001",
                },
                "params": {"on": True, "confirm": True},
                "dry_run": True,
            },
        )

    assert config_response.status_code == 200
    assert command_response.status_code == 200
    command = command_response.json()
    assert command["ok"] is True
    assert command["mqtt"]["status"] == "planned"
    assert command["mqtt"]["topic"] == "zigbee2mqtt/kitchen_light/set"
    assert command["mqtt"]["payload"] == {"state": "ON"}

    await runtime_state.remove_config("test-kitchen-light")


@pytest.mark.anyio
async def test_command_route_rejects_read_only_expose() -> None:
    config_id = "read-only-light"
    runtime_state.registry.set(
        config_id,
        {
            "device_id": config_id,
            "config_id": config_id,
            "mqtt_server": "mqtt://broker.local:1883",
            "mqtt_topic": "zigbee2mqtt/read-only-light",
            "capabilities": ["state", "refresh"],
            "exposes": [
                {"capability": "state", "property": "state", "access": {"set": False}}
            ],
            "control_enabled": True,
            "allowed_commands": ["set_state"],
        },
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/command",
            json={
                "command": "set_state",
                "config_id": config_id,
                "device_id": config_id,
                "args": {"on": True, "confirm": True},
                "dry_run": True,
            },
        )

    assert response.status_code == 400
    assert "not writable" in response.json()["detail"]
    await runtime_state.remove_config(config_id)


@pytest.mark.anyio
async def test_command_route_replays_key_without_repeating_mqtt_effect(
    monkeypatch,
) -> None:
    published: list[tuple[str, dict[str, object], bool]] = []

    class FakePublishingClient:
        def __init__(self, *, base_url: str) -> None:
            self.base_url = base_url

        async def mqtt_publish(
            self,
            topic: str,
            payload: dict[str, object],
            *,
            dry_run: bool = False,
        ) -> dict[str, object]:
            published.append((topic, payload, dry_run))
            return {
                "ok": True,
                "status": "published",
                "topic": topic,
                "payload": payload,
            }

        async def mqtt_publish_confirmed(
            self,
            topic: str,
            payload: dict[str, object],
            *,
            dry_run: bool = False,
            timeout_seconds: float = 5.0,
            still_active=None,
            expected_ieee=None,
            expected_endpoint=None,
        ) -> dict[str, object]:
            assert expected_ieee == "idempotent-light"
            assert timeout_seconds == 5.0
            assert still_active()
            receipt = await self.mqtt_publish(topic, payload, dry_run=dry_run)
            return {**receipt, "status": "confirmed", "outcome": "device_state_converged",
                    "observed": payload, "binding_generation": "one",
                    "published_sequence": 1, "observed_sequence": 2}

    monkeypatch.setattr(command_routes, "Zigbee2MqttSidecarClient", FakePublishingClient)
    runtime_state.registry.set(
        "idempotent-light",
        {
            "device_id": "idempotent-light",
            "config_id": "idempotent-light",
            "mqtt_server": "mqtt://broker.local:1883",
            "mqtt_topic": "zigbee2mqtt/idempotent-light",
            "capabilities": ["state", "refresh"],
            "control_enabled": True,
            "allowed_commands": ["set_state"],
        },
    )
    headers = {"X-PiPhi-Idempotency-Key": "zigbee-action-idempotency-1"}
    payload = {
        "command": "set_state",
        "config_id": "idempotent-light",
        "device_id": "idempotent-light",
        "args": {"on": True, "confirm": True},
    }
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
    ) as client:
        first = await client.post("/command", json=payload, headers=headers)
        replay = await client.post("/command", json=payload, headers=headers)

    assert first.status_code == 202
    assert replay.status_code == 202
    assert first.json()["ok"] is False
    assert replay.json()["retryable"] is False
    assert first.json()["replayed"] is False
    assert replay.json()["replayed"] is True
    assert published == [
        ("zigbee2mqtt/idempotent-light/set", {"state": "ON"}, False)
    ]
    await runtime_state.remove_config("idempotent-light")


@pytest.mark.anyio
async def test_config_sync_accepts_core_snapshot_payloads() -> None:
    source_id = "snapshot-motion-sensor-source"
    config_id = "snapshot-motion-sensor"
    await runtime_state.remove_config(source_id)
    await runtime_state.remove_config(config_id)
    runtime_state.runtime.set_current_generation(None)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/config/sync",
            json={
                "container_id": "runtime-1",
                "generation": 12345,
                "configs": [
                    {
                        "id": source_id,
                        "config_id": config_id,
                        "container_id": "runtime-1",
                        "device_id": "0xb40e060fffe7068b",
                        "friendly_name": "Motion Sensor 1 In Bedroom",
                        "ieee_address": "0xb40e060fffe7068b",
                        "alias": "Third Reality Wireless motion sensor",
                        "mqtt_server": "mqtt://broker.local:1883",
                        "mqtt_base_topic": "zigbee2mqtt",
                        "mqtt_topic": "zigbee2mqtt/0xb40e060fffe7068b",
                        "capabilities": ["occupancy"],
                    },
                ],
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "synced"
    assert payload["generation"] == 12345
    assert payload["applied"] == [config_id]
    assert payload["active_config_ids"] == [config_id]
    assert runtime_state.config_sync.get_current_generation() == 12345
    assert runtime_state.registry.get(source_id) is None
    assert runtime_state.registry.get(config_id)["alias"] == "Third Reality Wireless motion sensor"
    assert runtime_state.registry.get(config_id)["device_id"] == "0xb40e060fffe7068b"
    assert runtime_state.registry.get(config_id)["mqtt_topic"] == "zigbee2mqtt/0xb40e060fffe7068b"

    await runtime_state.remove_config(source_id)
    await runtime_state.remove_config(config_id)
    runtime_state.runtime.set_current_generation(None)


@pytest.mark.anyio
async def test_config_sync_prefers_physical_zigbee_identity_over_uuid_device_id() -> None:
    config_id = "uuid-motion-sensor"
    await runtime_state.remove_config(config_id)
    runtime_state.runtime.set_current_generation(None)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(
            "/config/sync",
            json={
                "container_id": "runtime-1",
                "generation": 12346,
                "configs": [
                    {
                        "id": config_id,
                        "container_id": "runtime-1",
                        "device_id": "15201897-88fa-4ab4-9fd8-f689cf0c402b",
                        "friendly_name": "Motion Sensor 1 In Bedroom",
                        "ieee_address": "0xb40e060fffe7068b",
                        "mqtt_server": "mqtt://broker.local:1883",
                        "mqtt_base_topic": "zigbee2mqtt",
                        "mqtt_topic": "zigbee2mqtt/0xb40e060fffe7068b",
                        "capabilities": ["occupancy"],
                    },
                ],
            },
        )

    assert response.status_code == 200
    entry = runtime_state.registry.get(config_id)
    assert entry["device_id"] == "0xb40e060fffe7068b"

    await runtime_state.remove_config(config_id)
    runtime_state.runtime.set_current_generation(None)


@pytest.mark.anyio
async def test_apply_config_starts_subscription_and_ingests_state(monkeypatch) -> None:
    started: list[FakeSubscriber] = []
    telemetry_deliveries: list[dict] = []

    class FakeSubscriber:
        def __init__(self, *, base_url, topics, on_message, on_gap=None):
            self.base_url = base_url
            self.topics = topics
            self.on_message = on_message
            self.on_gap = on_gap
            self.status = "stopped"
            self.message = None
            self.started_at = None
            started.append(self)

        def start(self):
            self.status = "running"
            for topic in self.topics:
                if topic.endswith("/availability"):
                    self.on_message(topic, "online")
                else:
                    self.on_message(topic, {"state": "ON", "brightness": 254,
                                            "last_seen": datetime.now(UTC).isoformat()})

        def stop(self):
            self.status = "stopped"

        def snapshot(self):
            return {"sidecar_url": self.base_url, "status": self.status, "topics": self.topics}

    monkeypatch.setattr(runtime_state, "SidecarMessageSubscriber", FakeSubscriber)
    monkeypatch.setattr(
        runtime_state,
        "schedule_telemetry_delivery",
        lambda **kwargs: telemetry_deliveries.append(kwargs),
    )
    await runtime_state.remove_config("test-kitchen-light")
    source_id = "subscribed-kitchen-source"
    config_id = "subscribed-kitchen-light"
    await runtime_state.apply_config(
        DeviceConfig(
            id=source_id,
            config_id=config_id,
            device_id="0xb40e060fffe7068b",
            friendly_name="Motion Sensor 1 In Bedroom",
            ieee_address="0xb40e060fffe7068b",
            mqtt_topic="zigbee2mqtt/0xb40e060fffe7068b",
            sidecar_base_url="http://sidecar.local:8720",
            capabilities=["state", "brightness_percent"],
        )
    )

    assert runtime_state.registry.get(source_id) is None
    snapshot = runtime_state.registry.state_snapshots[config_id]
    assert "zigbee2mqtt/0xb40e060fffe7068b" in started[0].topics
    assert "zigbee2mqtt/0xb40e060fffe7068b/availability" in started[0].topics
    assert snapshot["state"]["state"] is True
    assert snapshot["state"]["brightness_percent"] == 100
    assert snapshot["state"]["availability"] is True
    assert runtime_state.mqtt_subscription_snapshot()["running"] is True
    assert not telemetry_deliveries

    runtime_state.stop_mqtt_subscriptions()
    await runtime_state.remove_config(source_id)
    await runtime_state.remove_config(config_id)


def test_sidecar_subscriber_surfaces_journal_gap(monkeypatch) -> None:
    gaps: list[dict] = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "messages": [],
                "sequence": 9,
                "gap": {"from_sequence": 3, "to_sequence": 7},
            }

    class Client:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def post(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr("piphi_network_zigbee.sidecar_client.httpx.Client", Client)
    subscriber = SidecarMessageSubscriber(
        base_url="http://sidecar.local:8720",
        topics=["zigbee2mqtt/kitchen"],
        on_message=lambda _topic, _payload: None,
        on_gap=gaps.append,
    )

    assert subscriber._poll_once() is True
    assert gaps == [{"from_sequence": 3, "to_sequence": 7}]
    assert subscriber.snapshot()["gap"] == {"from_sequence": 3, "to_sequence": 7}


@pytest.mark.anyio
async def test_device_availability_starts_unknown_and_bridge_disconnect_propagates(
    monkeypatch,
) -> None:
    class QuietSubscriber:
        def __init__(self, *, base_url, topics, on_message, on_gap=None):
            self.base_url = base_url
            self.topics = topics
            self.on_message = on_message
            self.on_gap = on_gap
            self.status = "starting"
            self.message = None
            self.started_at = None

        def start(self):
            return None

        def stop(self):
            self.status = "stopped"

        def snapshot(self):
            return {"status": self.status, "topics": self.topics}

    monkeypatch.setattr(runtime_state, "SidecarMessageSubscriber", QuietSubscriber)
    monkeypatch.setattr(runtime_state, "schedule_telemetry_delivery", lambda **kwargs: None)
    config_id = "availability-sensor"
    await runtime_state.apply_config(
        DeviceConfig(
            id=config_id,
            friendly_name="availability-sensor",
            ieee_address="0x00158d0000000002",
            mqtt_topic="zigbee2mqtt/availability-sensor",
            sidecar_base_url="http://sidecar.local:8720",
        )
    )
    initial = runtime_state.registry.state_snapshots[config_id]["state"]
    assert initial["connected"] is False
    assert initial["availability"] is None
    assert initial["availability_status"] == "unknown"

    device_subscription = ZigbeeMqttSubscription(
        topic="zigbee2mqtt/availability-sensor/availability",
        config_id=config_id,
        device_id="0x00158d0000000002",
        kind="availability",
    )
    runtime_state._handle_mqtt_payload(device_subscription, {"availability": "online"})
    recovered = runtime_state.registry.state_snapshots[config_id]["state"]
    assert recovered["connected"] is True
    assert recovered["availability"] is True
    assert recovered["availability_updated_at"] is not None

    runtime_state._handle_bridge_availability(
        "http://sidecar.local:8720", "offline", reason="broker_disconnected"
    )
    disconnected = runtime_state.registry.state_snapshots[config_id]["state"]
    assert disconnected["connected"] is False
    assert disconnected["availability"] is False
    assert disconnected["bridge_available"] is False
    assert disconnected["availability_reason"] == "broker_disconnected"

    runtime_state._handle_bridge_availability("http://sidecar.local:8720", "online")
    still_waiting = runtime_state.registry.state_snapshots[config_id]["state"]
    assert still_waiting["connected"] is False
    assert still_waiting["availability_status"] == "unknown"

    runtime_state._handle_mqtt_payload(device_subscription, {"availability": "online"})
    assert runtime_state.registry.state_snapshots[config_id]["state"]["connected"] is True
    runtime_state._handle_bridge_availability("http://sidecar.local:8720", "online")
    remains_online = runtime_state.registry.state_snapshots[config_id]["state"]
    assert remains_online["connected"] is True
    assert remains_online["availability_status"] == "online"
    runtime_state.stop_mqtt_subscriptions()
    await runtime_state.remove_config(config_id)
