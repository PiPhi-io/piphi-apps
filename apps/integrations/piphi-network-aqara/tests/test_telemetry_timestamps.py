import asyncio
from datetime import UTC, datetime

import pytest

from piphi_network_aqara import runtime
from piphi_network_aqara.cloud.models import (
    AqaraResourceInfo,
    AqaraResourceValue,
    AqaraTraitInfo,
    AqaraTraitValue,
)

DID = "lumi.multi.9999"
T0 = 1710000000000
FIRST = "2024-03-09T16:00:00+00:00"
SECOND = "2024-03-09T16:00:01.123000+00:00"
INVALID = [None, "bad", 0, -1, True, 4102444800000, 10**30]
HEALTH = {"connected": True, "read_failed": False}


@pytest.fixture
def events(monkeypatch):
    calls = []
    monkeypatch.setattr(runtime, "schedule_event_delivery", lambda **kw: calls.append(kw))
    return calls


@pytest.fixture
def deliveries(monkeypatch, events):
    calls = []
    monkeypatch.setattr(runtime, "schedule_telemetry_delivery", lambda **kw: calls.append(kw))
    return calls


def poll(temp_time, humidity_time=T0, motion_time=T0, *, trait_time=None):
    entry = {
        "config_id": "multi", "did": DID, "device_model": "aqara.sensor.multi",
        "device_name": "Multi", "device_state": 1, "access_token": "synthetic-token",
        "app_key": "fixture-only",
    }
    runtime.registry.set("multi", entry)
    rows = [
        ("0.1.85", "Temperature value", "0", temp_time),
        ("0.2.85", "Humidity value", "47", humidity_time),
        ("2.1.85", "motion", "0", motion_time),
    ]
    snapshot = runtime._build_snapshot(
        entry=entry,
        resources=[AqaraResourceInfo(rid, name=name, description=name, access=3) for rid, name, _, _ in rows],
        values=[AqaraResourceValue(DID, rid, value, time) for rid, _, value, time in rows],
        traits=[AqaraTraitInfo(1, "Thermostat", "FanMode", readable=True, subscribable=True,
                               supported_values={"Auto": "0", "Low": "1"})],
        trait_values=[AqaraTraitValue(1, "Thermostat", "FanMode", "0", trait_time)],
    )
    runtime._update_state_snapshot(config_id="multi", entry=entry, snapshot=snapshot)


def measurements(calls):
    result = []
    for call in calls:
        metrics = {k: v for k, v in call["metrics"].items() if k not in HEALTH}
        assert set(call.get("units") or {}) <= metrics.keys()
        if metrics:
            result.append((call["timestamp"], metrics))
    return sorted(result, key=lambda pair: pair[0])


@pytest.mark.parametrize("time", INVALID)
def test_undated_poll_only_reports_health(deliveries, time):
    poll(time, time, time)
    assert [call["metrics"] for call in deliveries] == [HEALTH]
    assert datetime.fromisoformat(deliveries[0]["timestamp"]).tzinfo == UTC
    assert runtime._existing_state("multi")["sampled_at"] is None


@pytest.mark.asyncio
async def test_trait_watermark_does_not_transfer_values_between_endpoints(deliveries, async_client):
    poll(T0, trait_time=T0)
    await push(async_client, msgType="spec_report", data=[{
        "deviceId": DID, "endpointId": 1, "functionCode": "Thermostat",
        "traitCode": "FanMode", "time": T0 + 1123, "value": 1,
    }])
    entry = runtime.registry.get("multi")
    for endpoint in (2, 1):
        deliveries.clear()
        snapshot = runtime._build_snapshot(
            entry=entry, resources=[], values=[],
            traits=[AqaraTraitInfo(endpoint, "Thermostat", "FanMode", readable=True, subscribable=True,
                                   supported_values={"Auto": "0", "Low": "1"})],
            trait_values=[AqaraTraitValue(endpoint, "Thermostat", "FanMode", "0", T0)],
        )
        runtime._update_state_snapshot(config_id="multi", entry=entry, snapshot=snapshot)
        if endpoint == 2:
            assert measurements(deliveries) == [(FIRST, {"fan_mode": "auto"})]
        else:
            assert measurements(deliveries) == []
            assert "fan_mode" not in runtime._existing_state("multi")


def test_poll_groups_only_equal_source_times(deliveries):
    poll(T0, T0 + 1123, trait_time=T0 + 1123)
    assert measurements(deliveries) == [
        (FIRST, {"temperature_c": 0, "motion_detected": False}),
        (SECOND, {"humidity_percent": 47, "fan_mode": "auto"}),
    ]
    assert runtime._existing_state("multi")["sampled_at"] is None


async def push(client, *, handled=1, **payload):
    response = await client.post(
        "/push/aqara", headers={"token": "synthetic-token"},
        json={"msgId": "sample", "time": T0 + 5000, **payload},
    )
    assert response.status_code == 200
    assert response.json()["handled"] == handled


@pytest.mark.asyncio
@pytest.mark.parametrize("time", INVALID)
async def test_push_cannot_borrow_envelope_or_cached_time(deliveries, async_client, time):
    poll(T0)
    deliveries.clear()
    item = {"subjectId": DID, "resourceId": "0.1.85", "value": 12}
    if time is not None:
        item["time"] = time
    await push(async_client, msgType="resource_report", data=[item], handled=0)
    assert not deliveries
    state = runtime._existing_state("multi")
    assert state["raw_resource_timestamps_ms"]["0.1.85"] == T0
    assert state["temperature_c"] == 0
    assert state["raw_resource_timestamps_ms"]["0.2.85"] == T0
    stale = await async_client.post(
        "/push/aqara", headers={"token": "synthetic-token"},
        json={"msgId": "older", "msgType": "resource_report", "data": [{**item, "time": T0 - 1}]},
    )
    assert stale.json()["handled"] == 0


@pytest.mark.asyncio
async def test_first_undated_push_still_reports_health_only(deliveries, async_client):
    poll(None)
    deliveries.clear()
    await push(async_client, msgType="resource_report", data=[
        {"subjectId": DID, "resourceId": "0.1.85", "value": 12},
    ])
    assert [call["metrics"] for call in deliveries] == [HEALTH]
    assert "0.1.85" not in runtime._existing_state("multi")["raw_resource_timestamps_ms"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "item", "expected"), [
    ("resource_report", {"subjectId": DID, "resourceId": "0.1.85", "value": 0}, {"temperature_c": 0}),
    ("resource_report", {"subjectId": DID, "resourceId": "2.1.85", "value": False}, {"motion_detected": False}),
    ("spec_report", {"deviceId": DID, "endpointId": 1, "functionCode": "Thermostat",
                     "traitCode": "FanMode", "value": 1}, {"fan_mode": "low"}),
])
async def test_partial_push_only_delivers_reported_value(deliveries, async_client, kind, item, expected):
    poll(T0)
    deliveries.clear()
    await push(async_client, msgType=kind, data=[{**item, "time": str(T0 + 1123)}])
    assert measurements(deliveries) == [(SECOND, expected)]
    assert runtime._existing_state("multi")["humidity_percent"] == 47
    assert runtime._existing_state("multi")["sampled_at"] is None


@pytest.mark.asyncio
async def test_connectivity_push_is_health_only(deliveries, async_client):
    poll(T0, trait_time=T0)
    deliveries.clear()
    await push(async_client, eventType="gateway_offline", data={"did": DID})
    assert [call["metrics"] for call in deliveries] == [{**HEALTH, "connected": False}]
    assert runtime._existing_state("multi")["sampled_at"] == FIRST


@pytest.mark.asyncio
async def test_push_groups_by_item_time_and_keeps_undated_siblings_out(deliveries, async_client):
    poll(T0 - 1, motion_time=T0 - 1)
    deliveries.clear()
    response = await async_client.post(
        "/push/aqara", headers={"token": "synthetic-token"},
        json={
            "msgId": "mixed", "msgType": "resource_report", "time": T0 + 5000,
            "data": [
                {"subjectId": DID, "resourceId": "0.1.85", "time": T0, "value": 9},
                {"subjectId": DID, "resourceId": "0.2.85", "value": 49},
                {"subjectId": DID, "resourceId": "2.1.85", "time": T0, "value": False},
                {"subjectId": DID, "resourceId": "0.1.85", "time": T0 + 1123, "value": 10},
            ],
        },
    )
    assert response.status_code == 200
    assert measurements(deliveries) == [
        (FIRST, {"temperature_c": 9, "motion_detected": False}),
        (SECOND, {"temperature_c": 10}),
    ]
    assert len(deliveries) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("poll_time", [T0 + 1, None, T0 + 1123])
@pytest.mark.parametrize("race", [False, True])
async def test_poll_cannot_roll_back_push_evidence(
    deliveries, events, async_client, fake_cloud_client, monkeypatch, poll_time, race
):
    poll(T0, trait_time=T0)
    model = "aqara.sensor.multi"
    fake_cloud_client.resources_by_model[model] = [
        AqaraResourceInfo("0.1.85", name="Temperature value", description="Temperature value", access=3),
        AqaraResourceInfo("0.2.85", name="Humidity value", description="Humidity value", access=3),
    ]
    fake_cloud_client.values_by_did[DID] = [
        AqaraResourceValue(DID, "0.1.85", "2", poll_time),
        AqaraResourceValue(DID, "0.2.85", "53", T0 + 2000),
    ]
    fake_cloud_client.traits_by_model[model] = [
        AqaraTraitInfo(1, "Thermostat", "FanMode", readable=True, subscribable=True,
                       supported_values={"Auto": "0", "Low": "1"}),
    ]
    started, release = asyncio.Event(), asyncio.Event()

    async def trait_values(credentials, *, device_id, traits):
        started.set()
        await release.wait()
        return [AqaraTraitValue(1, "Thermostat", "FanMode", "0", poll_time)]

    monkeypatch.setattr(fake_cloud_client, "trait_values", trait_values)
    reports = {
        "resource_report": {"subjectId": DID, "resourceId": "0.1.85", "value": 18},
        "spec_report": {"deviceId": DID, "endpointId": 1, "functionCode": "Thermostat",
                        "traitCode": "FanMode", "value": 1},
    }
    async with asyncio.timeout(5):
        if race:
            task = asyncio.create_task(runtime._read_and_store("multi"))
            await started.wait()
        for kind, item in reports.items():
            await push(async_client, msgId=kind, msgType=kind, data=[{**item, "time": T0 + 1123}])
        assert {e["event_type"]: e["payload"]["sampled_at"] for e in events} == {
            "aqara.resource_report": SECOND, "aqara.trait_report": SECOND,
        }
        deliveries.clear()
        release.set()
        await (task if race else runtime._read_and_store("multi"))
    assert measurements(deliveries) == [("2024-03-09T16:00:02+00:00", {"humidity_percent": 53})]
    assert deliveries[-1]["metrics"] == HEALTH
    state = runtime._existing_state("multi")
    assert state["temperature_c"] == 18 and state["fan_mode"] == "low"
    assert state["raw_resources"]["0.1.85"] == "18"
    assert state["sampled_at"] is None
    deliveries.clear()
    for kind, item in reports.items():
        response = await async_client.post(
            "/push/aqara", headers={"token": "synthetic-token"},
            json={"msgId": "late-" + kind, "msgType": kind,
                  "data": [{**item, "time": T0 + 500, "value": 0}]},
        )
        assert response.json()["handled"] == 0
        await push(async_client, msgId="new-" + kind, msgType=kind,
                   data=[{**item, "time": T0 + 3000, "value": 0}])
    assert [metrics for _, metrics in measurements(deliveries)] == [{"temperature_c": 0}, {"fan_mode": "auto"}]


@pytest.mark.asyncio
async def test_camera_and_safety_transitions_use_individual_evidence(deliveries, events, async_client):
    poll(T0)
    entry = runtime.registry.get("multi")
    resources = [
        AqaraResourceInfo("2.1.85", name="motion", description="motion", access=3),
        AqaraResourceInfo("3.2.85", name="water leak", description="water leak", access=3),
    ]
    for value, motion, leak in [("0", T0, T0), ("1", T0 + 1123, T0 + 2000)]:
        snapshot = runtime._build_snapshot(entry=entry, resources=resources, values=[
            AqaraResourceValue(DID, "2.1.85", value, motion),
            AqaraResourceValue(DID, "3.2.85", value, leak),
        ])
        runtime._update_state_snapshot(config_id="multi", entry=entry, snapshot=snapshot)
    assert {e["event_type"]: e["payload"]["sampled_at"] for e in events} == {
        "aqara.camera.motion.detected": SECOND,
        "aqara.safety.leak.detected": "2024-03-09T16:00:02+00:00",
    }
    events.clear()
    await push(async_client, msgType="resource_report", data=[
        {"subjectId": DID, "resourceId": "2.1.85", "value": 0, "time": T0 + 3000},
    ])
    assert {e["event_type"]: e["payload"]["sampled_at"] for e in events} == {
        "aqara.camera.motion.cleared": "2024-03-09T16:00:03+00:00",
        "aqara.resource_report": "2024-03-09T16:00:03+00:00",
    }
    assert runtime._existing_state("multi")["sampled_at"] is None


def publish_rows(entry, rows):
    snapshot = runtime._build_snapshot(
        entry=entry,
        resources=[AqaraResourceInfo(key, name=name, description=name, access=3) for key, name, _, _ in rows],
        values=[AqaraResourceValue(DID, key, value, time) for key, _, value, time in rows],
    )
    runtime._update_state_snapshot(config_id="multi", entry=entry, snapshot=snapshot)


@pytest.mark.parametrize("conflict", [T0 + 1122, T0 + 1123])
def test_poll_cannot_clear_active_signals_until_source_advances(deliveries, events, conflict):
    poll(T0)
    entry = runtime.registry.get("multi")
    signals = [("3.2.85", "water leak"), ("2.1.85", "motion")]
    publish_rows(entry, [(key, name, "1", T0 + 1123) for key, name in signals])
    deliveries.clear()
    events.clear()
    publish_rows(entry, [
        *((key, name, "0", conflict) for key, name in signals),
        ("0.2.85", "Humidity value", "0", T0 + 2000),
    ])
    state = runtime._existing_state("multi")
    assert state["leak_detected"] is True and state["motion_detected"] is True
    for key, _ in signals:
        assert state["raw_resources"][key] == "1"
        assert state["raw_resource_timestamps_ms"][key] == T0 + 1123
    assert events == []
    assert measurements(deliveries) == [("2024-03-09T16:00:02+00:00", {"humidity_percent": 0})]
    deliveries.clear()
    publish_rows(entry, [(key, name, "0", T0 + 3000) for key, name in signals])
    assert {event["event_type"] for event in events} == {
        "aqara.safety.leak.cleared", "aqara.camera.motion.cleared",
    }
    assert measurements(deliveries) == [
        ("2024-03-09T16:00:03+00:00", {"leak_detected": False, "motion_detected": False}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("push_first", [False, True])
async def test_reordered_temperature_binding_restores_only_its_own_raw_observation(
    deliveries, async_client, push_first
):
    poll(T0)
    entry = runtime.registry.get("multi")
    first, second = "0.1.85", "0.9.85"
    if push_first:
        publish_rows(entry, [(second, "Room temperature", "25", T0)])
        await push(async_client, msgType="resource_report", data=[
            {"subjectId": DID, "resourceId": second, "time": T0 + 1123, "value": 27},
        ])
    publish_rows(entry, [
        (first, "Temperature value", "12", T0 + 3000),
        (second, "Room temperature", "27", T0 + 1123),
    ])
    assert runtime._existing_state("multi")["temperature_c"] == 12
    deliveries.clear()
    publish_rows(entry, [
        (second, "Room temperature", "9", T0),
        (first, "Temperature value", "3", T0),
    ])
    state = runtime._existing_state("multi")
    assert entry["capability_bindings"]["temperature_c"] == second
    assert state["temperature_c"] == 27
    assert state["raw_resources"] == {first: "12", second: "27"}
    assert state["raw_resource_timestamps_ms"] == {first: T0 + 3000, second: T0 + 1123}
    assert measurements(deliveries) == []
    publish_rows(entry, [(second, "Room temperature", "0", T0 + 2000)])
    assert measurements(deliveries) == [("2024-03-09T16:00:02+00:00", {"temperature_c": 0})]


@pytest.mark.asyncio
@pytest.mark.parametrize("baseline", ["poll", "push"])
@pytest.mark.parametrize("invalid_time", [T0, None])
async def test_push_cannot_clear_dated_leak_without_newer_evidence(
    deliveries, events, async_client, baseline, invalid_time
):
    poll(T0)
    entry = runtime.registry.get("multi")
    initial, time = ("1", T0) if baseline == "poll" else ("0", T0 - 1)
    publish_rows(entry, [("3.2.85", "water leak", initial, time)])
    item = {"subjectId": DID, "resourceId": "3.2.85"}
    if baseline == "push":
        await push(async_client, msgId="active", msgType="resource_report", data=[{**item, "time": T0, "value": 1}])
    before = runtime._existing_state("multi")
    assert before["leak_detected"] is True
    deliveries.clear()
    events.clear()
    for value in (False, True):
        report = {**item, "value": value}
        if invalid_time is not None:
            report["time"] = invalid_time
        response = await async_client.post(
            "/push/aqara", headers={"token": "synthetic-token"},
            json={"msgId": f"stale-{value}", "msgType": "resource_report", "data": [report]},
        )
        assert runtime._existing_state("multi")["leak_detected"] is True
        assert runtime._existing_state("multi") == before
        assert not events and not deliveries
        assert response.json()["handled"] == 0
    await push(async_client, msgId="clear", msgType="resource_report", data=[
        {**item, "time": T0 + 1123, "value": False},
    ])
    assert measurements(deliveries) == [(SECOND, {"leak_detected": False})]
    assert [event["event_type"] for event in events].count("aqara.safety.leak.cleared") == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("baseline", ["poll", "push"])
async def test_same_time_trait_push_cannot_replace_or_replay_mode(deliveries, events, async_client, baseline):
    poll(T0, trait_time=T0 if baseline == "poll" else None)
    item = {"deviceId": DID, "endpointId": 1, "functionCode": "Thermostat", "traitCode": "FanMode"}
    if baseline == "push":
        await push(async_client, msgId="initial", msgType="spec_report", data=[{**item, "time": T0, "value": 0}])
    before = runtime._existing_state("multi")
    deliveries.clear()
    events.clear()
    for value in (1, 0):
        await push(async_client, msgId=f"conflict-{value}", msgType="spec_report",
                   data=[{**item, "time": T0, "value": value}], handled=0)
        assert runtime._existing_state("multi") == before
        assert not events and not deliveries
    await push(async_client, msgType="spec_report", data=[{**item, "time": T0 + 1123, "value": 1}])
    assert measurements(deliveries) == [(SECOND, {"fan_mode": "low"})]


@pytest.mark.asyncio
async def test_distinct_button_actions_can_share_a_time_or_be_undated(deliveries, events, async_client):
    poll(T0)
    entry = runtime.registry.get("multi")
    snapshot = runtime._build_snapshot(
        entry=entry, resources=[], values=[],
        traits=[AqaraTraitInfo(2, "Button", "ButtonEvent", subscribable=True,
                               supported_values={"Single": "0", "Double": "1"})],
    )
    runtime._update_state_snapshot(config_id="multi", entry=entry, snapshot=snapshot)
    deliveries.clear()
    item = {"deviceId": DID, "endpointId": 2, "functionCode": "Button", "traitCode": "ButtonEvent"}
    for index, extra in enumerate(({"time": T0, "value": 0}, {"time": T0, "value": 1}, {"value": 0})):
        await push(async_client, msgId=f"action-{index}", msgType="spec_report", data=[{**item, **extra}])
    assert [(event["payload"]["action"], event["payload"]["sampled_at"]) for event in events] == [
        ("single", FIRST), ("double", FIRST), ("single", None),
    ]
    assert not deliveries
