import json
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_bermuda_presence import lifecycle, main, state
from piphi_network_bermuda_presence.coordinator import PresenceCoordinator

HEADERS = {"X-Container-Id": "bermuda-test", "X-PiPhi-Integration-Token": "bermuda-test-token"}
DEVICE = {
    "id": "replace", "gateway_url": "https://gateway.test",
    "api_token": "old-capability-canary", "consumer_id": "consumer",
    "selected_device_handles": ["ble_" + "1" * 32],
}


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/config", "/config/sync"])
@pytest.mark.parametrize("destination", ["https://other.test", "https://gateway.test:8443", "https://gateway.test/other"])
async def test_replacement_preflight_precedes_every_registration(monkeypatch, path, destination):
    start, stop = AsyncMock(), AsyncMock()
    monkeypatch.setattr(PresenceCoordinator, "start", start)
    monkeypatch.setattr(PresenceCoordinator, "stop", stop)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app), base_url="http://app", headers=HEADERS
    ) as client:
        try:
            assert (await client.post("/config", json=DEVICE)).status_code == 200
            start.reset_mock()
            changed = DEVICE | {"gateway_url": destination}
            first = DEVICE | {"id": "first", "consumer_id": "other", "selected_device_handles": ["ble_" + "2" * 32]}
            body = changed if path == "/config" else {"container_id": "bermuda-test", "configs": [first, changed]}
            result = await client.post(path, json=body)
            assert result.status_code == 409
            assert "canary" not in result.text
            start.assert_not_called()
            stop.assert_not_called()
            assert state.registry.ids() == ["replace"]
            fresh = changed | {"api_token": "new-capability-canary"}
            assert (await client.post("/config", json=fresh)).status_code == 200
        finally:
            for key in ("first", "replace"):
                await state.remove_config(key)


@pytest.mark.anyio
async def test_conflicting_cache_does_not_register_or_fetch_core(monkeypatch, tmp_path):
    cache = tmp_path / "snapshot.json"
    other = DEVICE | {"id": "other", "gateway_url": "https://other.test"}
    cache.write_text(json.dumps({"container_id": "bermuda-test", "configs": [DEVICE, other]}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(cache))
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    core, start = AsyncMock(), AsyncMock()
    monkeypatch.setattr(PresenceCoordinator, "start", start)
    await lifecycle.startup_sync(state.runtime, core)
    core.get.assert_not_called()
    start.assert_not_called()
    assert not state.registry.ids()
