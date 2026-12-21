import asyncio
import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from piphi_network_passive_ble_monitor import lifecycle, main, state
from piphi_network_passive_ble_monitor.gateway import ObservationPage

HEADERS = {"X-Container-Id": "test-container", "X-PiPhi-Integration-Token": "test-token"}
DEVICE = {
    "id": "replace", "gateway_url": "https://gateway.test",
    "gateway_token": "old-capability-canary", "device_handle": "ble_" + "1" * 32,
}


@pytest.fixture
def gateway(monkeypatch):
    client = AsyncMock()
    client.snapshot.return_value = ObservationPage((), 0, True)
    factory = Mock(return_value=client)
    monkeypatch.setattr(state, "gateway_client", factory)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    return factory


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/config", "/config/sync"])
async def test_rejected_startup_resumes_one_poller_only_after_success(monkeypatch, tmp_path, gateway, path):
    cache = tmp_path / "snapshot.json"
    cache.write_text(json.dumps({"container_id": "foreign", "configs": [DEVICE]}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(cache))
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def poll():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    loop = AsyncMock(side_effect=poll)
    monkeypatch.setattr(lifecycle, "scan_poll_loop", loop)
    body = DEVICE if path == "/config" else {"container_id": "test-container", "configs": [DEVICE]}
    async with lifecycle.lifespan(main.app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://app"
    ) as client:
        try:
            assert (await client.post(path, json=body)).status_code == 401
            assert (await client.post(path, json={"id": "bad"}, headers=HEADERS)).status_code == 422
            empty = {"container_id": "test-container", "configs": []}
            assert (await client.post("/config/sync", json=empty, headers=HEADERS)).status_code == 200
            loop.assert_not_called()
            gateway.assert_not_called()
            for _ in range(2):
                assert (await client.post(path, json=body, headers=HEADERS)).status_code == 200
                await asyncio.wait_for(started.wait(), 1)
            loop.assert_awaited_once()
        finally:
            await state.remove_config(DEVICE["id"])
    assert stopped.is_set()


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/config", "/config/sync"])
@pytest.mark.parametrize("reuse", ["gateway_token", "bind_key"])
async def test_replacement_checks_all_credentials_before_any_io(gateway, path, reuse):
    old = DEVICE | {"bind_key": "ab" * 16}
    fresh = old | {"gateway_url": "https://other.test", "gateway_token": "new-capability-canary", "bind_key": "cd" * 16}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://app", headers=HEADERS
    ) as client:
        try:
            assert (await client.post("/config", json=old)).status_code == 200
            gateway.reset_mock()
            changed = fresh | {reuse: old[reuse].upper() if reuse == "bind_key" else old[reuse]}
            first = DEVICE | {"id": "first", "device_handle": "ble_" + "2" * 32}
            body = changed if path == "/config" else {"container_id": "test-container", "configs": [first, changed]}
            result = await client.post(path, json=body)
            assert result.status_code == 409
            assert "canary" not in result.text and old["bind_key"] not in result.text
            gateway.assert_not_called()
            gateway.return_value.unregister.assert_not_called()
            assert state.registry.ids() == ["replace"]
            assert (await client.post("/config", json=fresh)).status_code == 200
        finally:
            for key in ("first", "replace"):
                await state.remove_config(key)


@pytest.mark.anyio
async def test_conflicting_cache_does_not_probe_or_fetch_core(monkeypatch, tmp_path, gateway):
    cache = tmp_path / "snapshot.json"
    other = DEVICE | {"id": "other", "gateway_url": "https://other.test"}
    cache.write_text(json.dumps({"container_id": "test-container", "configs": [DEVICE, other]}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(cache))
    core = AsyncMock()
    assert not await lifecycle.startup_sync(state.runtime, core)
    core.get.assert_not_called()
    gateway.assert_not_called()
    assert not state.registry.ids()
