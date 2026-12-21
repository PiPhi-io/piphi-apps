import json
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_modbus import state
from piphi_network_modbus.lifecycle import startup_sync
from piphi_network_modbus.main import app

pytestmark = pytest.mark.anyio


async def test_health_is_liveness_only():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health")
        assert response.status_code == 200
        assert response.json() == {
            "status": "ok", "integration": {"id": "piphi-network-modbus"}, "runtime": {},
        }


@pytest.mark.parametrize("missing", ["both", "PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_first_request_cannot_provision_runtime(core_headers, monkeypatch, missing):
    for key in ("PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"):
        if missing in ("both", key):
            monkeypatch.delenv(key)
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED_TESTS", "true")
    auth = state.runtime.auth
    monkeypatch.setattr(auth, "container_id", "")
    monkeypatch.setattr(auth, "internal_token", "")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        for path in ("/config/sync", "/config", "/discover", "/command", "/deconfigure"):
            response = await client.post(path, headers=core_headers, json={"container_id": "secured-container", "configs": []})
            assert response.status_code == 503, path
        assert (await client.get("/contract")).status_code == 503
        assert not auth.container_id and not auth.internal_token
    fetch = AsyncMock()
    await startup_sync(state.runtime, fetch)
    fetch.get.assert_not_called()


async def test_exact_scope_before_dispatch(core_headers, monkeypatch):
    monkeypatch.setattr(state.runtime.auth, "container_id", "stale")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "stale")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/contract", headers=dict.fromkeys(core_headers, "stale"))).status_code == 401
        for key, value in core_headers.items():
            assert (await client.get("/contract", headers=[*core_headers.items(), (key, value)])).status_code == 401
            assert (await client.get("/contract", headers={**core_headers, key: "wrong"})).status_code == 401
            assert (await client.get("/contract", headers={**core_headers, key: value + ",other"})).status_code == 401
        client.headers.update(core_headers)
        conflict = {"container_id": "secured-container", "containerId": "other"}
        assert (await client.post("/config/sync", json=conflict)).status_code == 401
        for key in ("container_id", "containerId"):
            assert (await client.get("/contract", params=[(key, "secured-container")] * 2)).status_code == 401
            for value in ("other", "", None, 1):
                assert (await client.post("/command", json={"target": [{key: value}]})).status_code == 401
            raw = '{"%s":"other","%s":"secured-container"}' % (key, key)
            assert (await client.post("/deconfigure", content=raw)).status_code == 401
        assert (await client.post("/config/sync", json={"containerId": "secured-container", "configs": []})).status_code == 200
        assert state.runtime.auth.container_id == state.runtime.auth.internal_token == "stale"


@pytest.mark.parametrize("scope", ["secured-container", "other", None])
async def test_restore_validates_mount_and_core_before_apply(core_headers, monkeypatch, tmp_path, scope):
    path = tmp_path / "snapshot.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    config = {"id": "fixture", "host": "127.0.0.1", "extra": [{"containerId": scope}]}
    path.write_text(json.dumps({"container_id": "secured-container", "configs": [config]}))
    apply = AsyncMock()
    monkeypatch.setattr(type(state.config_sync), "apply_snapshot", apply)

    def core(request):
        assert request.url.params["container_id"] == "secured-container"
        assert all(request.headers[key] == value for key, value in core_headers.items())
        return httpx.Response(200, json=[{"config_data": config}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        await startup_sync(state.runtime, client)
    assert apply.await_count == (1 if scope == "secured-container" else 0)


async def test_restore_rejects_duplicate_scope_before_projection(core_headers, monkeypatch, tmp_path):
    path = tmp_path / "snapshot.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    duplicate = '"container_id":"other","container_id":"secured-container"'
    path.write_text('{' + duplicate + ',"configs":[]}')
    apply = AsyncMock()
    monkeypatch.setattr(type(state.config_sync), "apply_snapshot", apply)
    rows = '[{' + duplicate + ',"config_data":{"id":"test","host":"127.0.0.1"}}]'
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=rows))) as client:
        await startup_sync(state.runtime, client)
    apply.assert_not_called()
