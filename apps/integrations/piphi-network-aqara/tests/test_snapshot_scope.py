import asyncio

import pytest

from piphi_network_aqara import runtime
from piphi_network_aqara.cloud.client import AqaraCloudRequestError
from piphi_network_aqara.cloud.models import AqaraCloudDevice, AqaraResourceInfo, AqaraResourceValue


DID = "fixture.multi"
MODEL = "aqara.sensor.multi"
CONFIG = {
    "id": "scope-test", "did": DID, "region": "us", "open_id": "fixture-owner",
    "app_id": "fixture-app", "key_id": "fixture-key", "app_key": "fixture-only",
    "access_token": "fixture-token",
}
T0 = 1710000000000


def readings(value, time):
    return [AqaraResourceValue(DID, key, value, time) for key in ("2.1.85", "3.2.85")]


@pytest.fixture
def peer(fake_cloud_client, monkeypatch):
    fake_cloud_client.devices[DID] = AqaraCloudDevice(did=DID, name="Fixture", model=MODEL, state=1)
    fake_cloud_client.resources_by_model[MODEL] = [
        AqaraResourceInfo("2.1.85", name="motion", description="motion", access=3),
        AqaraResourceInfo("3.2.85", name="water leak", description="water leak", access=3),
    ]
    fake_cloud_client.values_by_did[DID] = readings("1", T0)
    events, metrics = [], []
    monkeypatch.setattr(runtime, "schedule_event_delivery", lambda **kw: events.append(kw["event_type"]))
    monkeypatch.setattr(runtime, "schedule_telemetry_delivery", lambda **kw: metrics.append(kw["metrics"]))
    return fake_cloud_client, events, metrics


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["app_id", "key_id"])
async def test_changed_scope_starts_without_transition_baseline(async_client, peer, field):
    cloud, events, metrics = peer
    (await async_client.post("/config", json=CONFIG)).raise_for_status()
    cloud.values_by_did[DID] = readings("0", T0 - 1000)
    events.clear()
    metrics.clear()
    (await async_client.post("/config", json={**CONFIG, field: "new-fixture"})).raise_for_status()
    assert {"motion_detected": False, "leak_detected": False} in metrics
    assert "aqara.camera.motion.cleared" not in events
    assert "aqara.safety.leak.cleared" not in events

    cloud.values_by_did[DID] = readings("1", T0 - 500)
    await runtime._read_and_store(CONFIG["id"])
    assert "aqara.camera.motion.detected" in events
    assert "aqara.safety.leak.detected" in events


@pytest.mark.asyncio
async def test_superseded_poll_exits_before_first_status_or_read(async_client, peer):
    cloud, events, metrics = peer
    config_id = CONFIG["id"]
    (await async_client.post("/config", json=CONFIG)).raise_for_status()
    old = runtime.registry.get(config_id)
    (await async_client.post("/config", json={**CONFIG, "key_id": "replacement"})).raise_for_status()
    await asyncio.sleep(0)
    status = dict(runtime.poll_status[config_id])
    events.clear()
    metrics.clear()
    cloud.values_by_did[DID] = readings("0", T0 + 1000)
    async with asyncio.timeout(2):
        await runtime._poll_config(config_id, 0, origin=old)
    assert runtime.poll_status[config_id] == status
    assert runtime._existing_state(config_id)["leak_detected"] is True
    assert not events and not metrics


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["failure", "success"])
async def test_late_poll_cannot_publish_against_replacement(async_client, peer, monkeypatch, outcome):
    cloud, events, metrics = peer
    config_id = CONFIG["id"]
    (await async_client.post("/config", json=CONFIG)).raise_for_status()
    started, release = asyncio.Event(), asyncio.Event()

    async def read(credentials, **kwargs):
        if credentials.app_id != CONFIG["app_id"]:
            return readings("0", T0 + 1000)
        started.set()
        await release.wait()
        if outcome == "failure":
            raise AqaraCloudRequestError("old poll failed")
        return readings("1", T0 + 2000)

    monkeypatch.setattr(cloud, "resource_values", read)
    # Drive a zero-delay poll separately so retiring the scheduled task does
    # not cancel the outstanding request before its result can race the swap.
    task = asyncio.create_task(runtime._poll_config(config_id, 0))
    try:
        async with asyncio.timeout(5):
            await started.wait()
            (await async_client.post("/config", json={**CONFIG, "app_id": "replacement"})).raise_for_status()
            await asyncio.sleep(0)
            status = dict(runtime.poll_status[config_id])
            events.clear()
            metrics.clear()
            release.set()
            await asyncio.sleep(0)
            state = runtime._existing_state(config_id)
            assert state["connected"] is True and state["leak_detected"] is False
            assert runtime.poll_status[config_id] == status
            assert events == [] and metrics == []
            assert task.done()
            await task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_current_poll_failure_reports_health_and_remains_cancellable(async_client, peer, monkeypatch):
    cloud, events, metrics = peer
    config_id = CONFIG["id"]
    (await async_client.post("/config", json=CONFIG)).raise_for_status()
    failed = asyncio.Event()

    async def read(credentials, **kwargs):
        failed.set()
        raise AqaraCloudRequestError("fixture failure")

    monkeypatch.setattr(cloud, "resource_values", read)
    task = asyncio.create_task(runtime._poll_config(config_id, 0))
    try:
        async with asyncio.timeout(5):
            await failed.wait()
            assert runtime._existing_state(config_id)["connected"] is False
            assert runtime.poll_status[config_id]["last_poll_error"]
            assert metrics[-1] == {"connected": False, "read_failed": True}
            assert events[-1] == "aqara.cloud.snapshot.failed"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
