import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

import piphi_network_airthings.runtime as runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_reading", [True, False], ids=["after-good", "first-install"])
@pytest.mark.parametrize(
    "empty_metrics", [{}, {"temp": "NaN", "humidity": 101, "battery": -1}],
    ids=["missing-metrics", "invalid-metrics"],
)
async def test_empty_observation_preserves_last_good_and_allows_valid_readings(
    async_client, fake_cloud_client, monkeypatch, prior_reading, empty_metrics,
):
    config_id, serial = "cfg-empty-observation", "fixture-serial"
    config = {
        "id": config_id,
        "container_id": "container-1",
        "client_id": "fixture-client",
        "client_secret": "fixture-placeholder",
        "account_id": "fixture-account",
        "serial_number": serial,
    }
    refresh = {"command": "refresh", "entity_id": f"device:{config_id}"}
    fake_cloud_client.devices[serial] = {
        "serialNumber": serial, "name": "Fixture", "type": "WAVE_MINI",
        "sensors": ["temp", "humidity"],
    }
    good_at = "2026-11-16T11:55:00+00:00"
    empty_at = "2026-11-16T11:59:00+00:00"
    later_at = "2026-11-16T12:00:00+00:00"
    now = "2026-11-16T12:00:00+00:00"
    telemetry, events = [], []

    async def send_metrics(*, metrics, timestamp, **kwargs):
        telemetry.append((timestamp, metrics))

    async def send_event(*, event_type, payload, **kwargs):
        events.append((event_type, payload))
        return True

    async def drain_delivery():
        poll = runtime.poll_tasks[config_id]
        tasks = runtime.runtime.process_state.background_tasks
        await asyncio.gather(*(task for task in tasks if task is not poll))

    monkeypatch.setattr(runtime, "_utc_now_iso", lambda: now)
    monkeypatch.setattr(runtime, "telemetry_client", SimpleNamespace(send_metrics=send_metrics))
    monkeypatch.setattr(runtime, "event_client", SimpleNamespace(send_event=send_event))
    empty_payload = {"data": {"recorded": empty_at, **empty_metrics}}
    good_payload = {"data": {"recorded": good_at, "temp": 21, "humidity": 85}}
    fake_cloud_client.samples[serial] = good_payload if prior_reading else empty_payload
    assert (await async_client.post("/config", json=config)).status_code == 200
    await drain_delivery()
    entry = runtime.registry.get(config_id)
    expected_observed_at = good_at if prior_reading else None
    expected_success_at = now if prior_reading else None
    mold_history = deepcopy(entry.get("mold_history")) if prior_reading else None
    if prior_reading:
        assert entry["last_delivered_sample_at"] == good_at
        telemetry.clear()
        events.clear()
        now = "2026-11-16T12:01:00+00:00"
        fake_cloud_client.samples[serial] = empty_payload
        response = await async_client.post("/command", json=refresh)
        assert response.status_code == 503
        await drain_delivery()

    state = runtime.registry.state_snapshots[config_id]["state"]
    assert state["available"] is False
    assert state["stale"] is True
    assert state["fetched_at"] == now
    assert state.get("temperature_c") == (21 if prior_reading else None)
    assert state.get("humidity_percent") == (85 if prior_reading else None)
    assert state.get("sampled_at") == state.get("source_observed_at") == expected_observed_at
    assert state.get("last_success_at") == expected_success_at
    assert runtime.poll_status[config_id].get("last_poll_succeeded") == expected_success_at
    assert runtime.poll_status[config_id]["last_sample_recorded_at"] == expected_observed_at
    assert entry.get("last_delivered_sample_at") == expected_observed_at
    assert entry.get("pending_sample_at") is None
    assert entry.get("mold_history") == mold_history
    assert telemetry == [(now, {"connected": True, "read_failed": False})]
    assert [event_type for event_type, _ in events] == ([] if prior_reading else ["device.configured"])
    if not prior_reading:
        assert state.get("stale_age_seconds") is None

    # A real measurement can still use the source timestamp the empty read had.
    now = "2026-11-16T12:02:00+00:00"
    fake_cloud_client.samples[serial] = {
        "data": {"recorded": empty_at, "temp": 0, "humidity": 101},
    }
    response = await async_client.post("/command", json=refresh)
    assert response.status_code == 200
    state = response.json()["state"]
    assert state["available"] is True and state["temperature_c"] == 0
    assert state["sampled_at"] == state["source_observed_at"] == empty_at
    await drain_delivery()
    assert (empty_at, {"temperature_c": 0}) in telemetry

    fake_cloud_client.samples[serial] = {
        "data": {"recorded": later_at, "temp": 22, "humidity": 45},
    }
    assert (await async_client.post("/command", json=refresh)).status_code == 200
    await drain_delivery()
    state = runtime.registry.state_snapshots[config_id]["state"]
    assert state["available"] is True and state["temperature_c"] == 22
    assert state["sampled_at"] == state["source_observed_at"] == later_at
    assert entry["last_delivered_sample_at"] == later_at
    assert [stamp for stamp, metrics in telemetry if "connected" not in metrics] == [empty_at, later_at]
