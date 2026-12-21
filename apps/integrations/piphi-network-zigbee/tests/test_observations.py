import asyncio
from datetime import UTC, datetime, timedelta
from queue import Queue
from types import SimpleNamespace
from uuid import uuid4

import pytest
from piphi_runtime_kit_python import schedule_telemetry_delivery

from piphi_network_zigbee import state
from piphi_network_zigbee.mqtt_runtime import (
    SourceObservation,
    decode_zigbee2mqtt_message,
    normalize_state_payload,
    observation_metric,
    subscriptions_for_entry,
)
from piphi_network_zigbee.zigbee_devices import entities_from_entry, normalize_exposes


@pytest.fixture
def sensor(monkeypatch):
    entry = {"config_id": uuid4().hex, "device_id": "0x00158d000000000a",
             "mqtt_topic": "zigbee2mqtt/hall", "capabilities": ["temperature_c", "humidity_percent"]}
    snapshots = {}

    def update(key, value, *, device_id):
        snapshots[key] = {"state": value}

    monkeypatch.setattr(state, "registry", SimpleNamespace(
        state_snapshots=snapshots, get=lambda key: entry, update_state=update,
    ))
    monkeypatch.setattr(state, "append_runtime_event", lambda *args: None)
    sent = []
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: sent.append(kw))
    subscription = subscriptions_for_entry(entry)[0]

    def receive(*samples, **body):
        state._handle_mqtt_payload(subscription, body, observations=samples)

    return entry, receive, sent


@pytest.mark.anyio
@pytest.mark.parametrize("key", [
    "smoke", "gas", "water_leak", "occupancy", "carbon_monoxide", "tamper", "battery_low",
])
async def test_invalid_alarm_neither_clears_nor_refreshes_subscriber(sensor, monkeypatch, key):
    entry, receive, sent = sensor
    entry["capabilities"] = [key]
    events = []
    monkeypatch.setattr(state, "_deliver_security_event", lambda **kw: events.append(kw["event_type"]))
    receive(**{key: True})
    snapshots = state.registry.state_snapshots
    active = snapshots[entry["config_id"]]
    invalid = ["invalid", "", None, 2, {}, [], "open", "closed"]
    if key != "occupancy":
        invalid.extend(["occupied", "unoccupied"])
    for bad in invalid:
        sample = SourceObservation(key, bad, datetime.now(UTC).isoformat())
        receive(sample, **{key: bad})
        assert snapshots[entry["config_id"]] is active
        assert observation_metric(entry, sample) is None
    assert not sent and not events
    receive(**{key: "OFF"})
    assert snapshots[entry["config_id"]]["state"][key] is False
    if key in {"smoke", "carbon_monoxide", "water_leak"}:
        assert len(events) == 1 and events[0].endswith(".cleared")


@pytest.mark.parametrize("positive,negative", [
    (True, False), (1, 0), ("1", "0"), (" TRUE ", "false"), ("ON", "off"),
])
def test_explicit_boolean_pairs_and_contact_inversion(positive, negative):
    for key in ("smoke", "gas", "water_leak", "occupancy", "carbon_monoxide", "tamper", "battery_low"):
        assert normalize_state_payload({key: positive})[key] is True
        assert normalize_state_payload({key: negative})[key] is False
    assert normalize_state_payload({"contact": positive})["contact_open"] is False
    assert normalize_state_payload({"contact": negative})["contact_open"] is True


def test_occupancy_and_contact_tokens_are_property_specific():
    for token, expected in (("occupied", True), ("unoccupied", False)):
        assert normalize_state_payload({"occupancy": token})["occupancy"] is expected
        assert not normalize_state_payload({"contact": token})
    for token, expected in (("open", True), ("closed", False)):
        assert normalize_state_payload({"contact": token})["contact_open"] is expected
        assert not normalize_state_payload({"occupancy": token})


@pytest.mark.anyio
async def test_explicit_false_availability_survives_both_decoders(sensor):
    entry, _, sent = sensor
    sub = subscriptions_for_entry(entry)[1]
    state._handle_sidecar_message({sub.topic: sub}, sub.topic, {"state": False})
    assert state.registry.state_snapshots[entry["config_id"]]["state"]["connected"] is False
    assert decode_zigbee2mqtt_message(b'{"availability":false}', kind="availability") == {"availability": False}
    assert not sent


@pytest.mark.anyio
async def test_malformed_sidecar_reports_do_not_claim_contact_or_stop_next_report(sensor):
    entry, _, sent = sensor
    sub = subscriptions_for_entry(entry)[0]
    for payload in ({"contact": "bad"}, {"availability": "bad"}, {"brightness": None},
                    {"state": "bad"}, {"last_seen": 1700000000}):
        state._handle_sidecar_message({sub.topic: sub}, sub.topic, payload)
        assert entry["config_id"] not in state.registry.state_snapshots
    state._handle_sidecar_message({sub.topic: sub}, sub.topic, {"contact": "open"})
    assert state.registry.state_snapshots[entry["config_id"]]["state"]["contact_open"] is True
    assert not sent


@pytest.mark.anyio
async def test_contact_and_envelope_clocks_do_not_redate_merged_state(sensor):
    entry, receive, sent = sensor
    now = datetime.now(UTC).isoformat()
    for key in ("last_seen", "timestamp", "observed_at"):
        receive(temperature=20, humidity=49, **{key: now})
    receive(temperature=20, humidity=51, observed_at=now, timestamp=now, last_seen=now)
    snapshot = state.registry.state_snapshots[entry["config_id"]]["state"]
    assert snapshot["humidity_percent"] == 51 and snapshot["temperature_c"] == 20
    assert not sent


@pytest.mark.anyio
@pytest.mark.parametrize("identity", [
    {"ieee_address": "0x00158d000000000b"},
    {"device": {"ieeeAddr": "0x00158d000000000b"}},
    {"endpoint": "right"},
])
async def test_contradictory_identity_is_not_local_state(sensor, identity):
    entry, receive, sent = sensor
    entry["exposes"] = normalize_exposes({"exposes": [
        {"name": "temperature", "property": "temperature", "endpoint": "left", "access": 1}
    ]})
    receive(SourceObservation("temperature", 21, datetime.now(UTC).isoformat()),
            temperature=21, **identity)
    assert entry["config_id"] not in state.registry.state_snapshots
    assert not sent


@pytest.mark.anyio
async def test_local_receipt_is_not_measurement_evidence(sensor):
    entry, receive, sent = sensor
    now = datetime.now(UTC)
    for index, time in enumerate([None, True, "bad", now.replace(tzinfo=None).isoformat(),
                                  (now - timedelta(hours=1)).isoformat(),
                                  (now + timedelta(minutes=1)).isoformat()]):
        receive(SourceObservation("temperature", index, time), temperature=index, last_seen=now.isoformat())
    receive(temperature=17)
    assert state.registry.state_snapshots[entry["config_id"]]["state"]["connected"]
    receive(availability="offline")
    receive(SourceObservation("temperature", 18, now.isoformat()), temperature=18, stale=True)
    receive(SourceObservation("temperature", 19, now.isoformat()), temperature=19, connected=False)
    receive(SourceObservation("temperature", 21, now.isoformat()), temperature=20)
    assert not sent


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", ["skipped", "refused", "uncertain", "success"])
async def test_only_proven_non_delivery_allows_resubmission(sensor, monkeypatch, outcome):
    _, receive, sent = sensor
    stamp = datetime.now(UTC).isoformat()

    def schedule(**kw):
        sent.append(kw)
        if outcome == "skipped":
            kw["on_skipped"]("missing_container_id", {})
        elif outcome == "refused":
            error = Exception("forbidden")
            error.status_code = 403
            kw["on_error"](error, {})
        elif outcome == "uncertain":
            kw["on_error"](TimeoutError(), {})

    monkeypatch.setattr(state, "schedule_telemetry_delivery", schedule)
    for _ in range(2):
        receive(SourceObservation("temperature", 20, stamp), temperature=20)
    assert len(sent) == (2 if outcome in {"skipped", "refused"} else 1)


@pytest.mark.anyio
async def test_observation_identity_is_source_time_per_metric(sensor):
    _, receive, sent = sensor
    now = datetime.now(UTC)
    before = now - timedelta(seconds=5)
    receive(SourceObservation("temperature", 20, before.isoformat()), temperature=20)
    receive(SourceObservation("temperature", 20, now.isoformat()), temperature=20)
    receive(SourceObservation("temperature", 22, before.isoformat()), temperature=22)
    receive(SourceObservation("temperature", 23, now.isoformat()),
            SourceObservation("humidity", 48, now.isoformat()), temperature=23, humidity=48)
    assert [(item["timestamp"], item["metrics"]) for item in sent] == [
        (before.isoformat(), {"temperature_c": 20}),
        (now.isoformat(), {"temperature_c": 20}),
        (now.isoformat(), {"humidity_percent": 48}),
    ]


@pytest.mark.anyio
async def test_write_only_and_colliding_endpoint_ids_are_held(sensor):
    entry, receive, sent = sensor
    entry["exposes"] = normalize_exposes({"exposes": [
        {"name": "temperature", "property": f"temperature_{index}", "endpoint": endpoint, "access": access}
        for index, (endpoint, access) in enumerate([("A", 1), ("a", 1), ("b", 2)])
    ]})
    receive(*(SourceObservation(f"temperature_{i}", 22+i, datetime.now(UTC).isoformat())
              for i in range(3)), temperature_0=22, temperature_1=23, temperature_2=24)
    assert not sent


@pytest.mark.anyio
async def test_sdk_schedule_only_dates_the_explicit_sample(sensor, monkeypatch):
    entry, receive, sent = sensor
    entry["container_id"] = "test-container"
    monkeypatch.setattr(state, "schedule_telemetry_delivery", schedule_telemetry_delivery)

    async def capture(self, **kwargs):
        sent.append(kwargs)

    monkeypatch.setattr(state.TelemetryClient, "send_metrics", capture)
    now = datetime.now(UTC) - timedelta(seconds=4)
    receive(temperature=22, timestamp=now.isoformat(), last_seen="bad")
    receive(SourceObservation("temperature", 23, now.isoformat().replace("+00:00", "Z")),
            temperature=23, humidity=58, last_seen=datetime.now(UTC).isoformat())
    await asyncio.sleep(0)
    assert [(item["timestamp"], item["metrics"]) for item in sent] == [
        (now.isoformat(), {"temperature_c": 23}),
    ]


@pytest.mark.anyio
async def test_endpoint_routing_uses_unique_advertised_property(sensor):
    entry, receive, sent = sensor
    entry["exposes"] = normalize_exposes({"exposes": [
        {"name": "temperature", "property": prop, "endpoint": endpoint, "access": 1}
        for endpoint in ("left", "right") for prop in ("temperature", f"temperature_{endpoint}")
    ]})
    stamp = datetime.now(UTC).isoformat()
    receive(SourceObservation("temperature", 90, stamp),
            SourceObservation("temperature_right", 21, stamp),
            SourceObservation("temperature_left", 20, stamp),
            temperature=90, temperature_right=21, temperature_left=20)
    left, right = entities_from_entry(entry)
    assert {item["device_id"]: item["metrics"] for item in sent} == {
        left["device_id"]: {"temperature_c": 20}, right["device_id"]: {"temperature_c": 21},
    }


def test_subscriber_thread_passes_epoch_milliseconds_to_sdk(sensor, monkeypatch):
    entry, receive, _ = sensor
    dispatched = Queue()

    async def capture(self, **kwargs):
        dispatched.put(kwargs)

    entry["container_id"] = "test-container"
    monkeypatch.setattr(state.TelemetryClient, "send_metrics", capture)
    millis = int(datetime.now(UTC).timestamp() * 1000) - 5000
    receive(temperature=12, last_seen=millis)
    receive(SourceObservation("temperature", 19, millis), temperature=19)
    delivery = dispatched.get(timeout=3)
    assert delivery["timestamp"] == datetime.fromtimestamp(millis / 1000, UTC).isoformat()
    assert delivery["config_id"] == entry["config_id"]
    assert delivery["metrics"] == {"temperature_c": 19}
