import json
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_mikrotik_router import lifecycle, state
from piphi_network_mikrotik_router.app import create_app
from piphi_network_mikrotik_router.routes import config

pytestmark = pytest.mark.anyio
HEADERS = {"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "test-token"}
DEVICE = {"id": "a", "host": "192.0.2.1", "username": "user", "password": "private-canary"}


@pytest.fixture
async def boundary(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owned")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.setattr(state.runtime.auth, "container_id", "owned")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "test-token")
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)
    apply = AsyncMock()
    monkeypatch.setattr(config, "apply_config", apply)
    monkeypatch.setattr(lifecycle, "apply_config", apply)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test", headers=HEADERS
    ) as client:
        yield client, apply


async def test_conflicting_config_cannot_rebind_runtime(boundary):
    client, apply = boundary
    response = await client.post("/config", headers={"X-Container-Id": "foreign"},
                                 json={**DEVICE, "container_id": "foreign"})
    assert state.runtime.auth.container_id == "owned"
    assert response.status_code == 401
    for key, value in HEADERS.items():
        response = await client.post("/config", headers=[*HEADERS.items(), (key, value)], json=DEVICE)
        assert response.status_code == 401
        assert (await client.get("/entities", headers={key: value + ",other"})).status_code == 401
        request = client.build_request("GET", "/entities")
        del request.headers[key]
        assert (await client.send(request)).status_code == 401
    for path, body in [
        ("/config", {**DEVICE, "container_id": "owned", "containerId": "foreign"}),
        ("/config/sync", {"container_id": "owned", "configs": [DEVICE, {"nested": [{"containerId": None}]}]}),
        ("/deconfigure", {"config_id": "a", "containerId": "foreign"}),
    ]:
        assert (await client.post(path, json=body)).status_code == 401
    raw = '{"container_id":"foreign","container_id":"owned",' + json.dumps(DEVICE)[1:]
    assert (await client.post("/config", content=raw)).status_code == 401
    assert (await client.get("/entities?containerId=foreign")).status_code == 401
    assert (await client.post("/config", json={**DEVICE, "configId": "b"})).status_code == 422
    apply.assert_not_awaited()
    assert (await client.post("/config", json=DEVICE)).status_code == 200
    assert apply.await_args.args[0].container_id == "owned"
    batch = {"containerId": "owned", "configs": [DEVICE, {**DEVICE, "id": "b", "username": ""}]}
    invalid = await client.post("/config/sync", json=batch)
    assert invalid.status_code == 422 and "private-canary" not in invalid.text
    apply.assert_awaited_once()
    batch["configs"] = [{**DEVICE, "containerId": "owned", "container_id": "owned"}]
    assert (await client.post("/config/sync", json=batch)).status_code == 200
    assert apply.await_count == 2


@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_stale_auth_cannot_provision_runtime(boundary, monkeypatch, missing):
    client, apply = boundary
    monkeypatch.delenv(missing)
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    assert (await client.post("/config", json=DEVICE)).status_code == 503
    core = AsyncMock()
    await lifecycle.startup_sync(state.runtime, core)
    core.get.assert_not_called()
    apply.assert_not_awaited()


async def test_restore_checks_raw_core_batch_before_apply(boundary, tmp_path, monkeypatch):
    _, apply = boundary
    mount = tmp_path / "configs.json"
    mount.write_text(json.dumps({"container_id": "owned", "configs": [DEVICE], "generation": 99}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(mount))
    rows = [{"config_id": "a", "config_data": DEVICE}]
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json=rows)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as core:
        for bad in ({"containerId": "foreign"}, {"configId": "a"}, {"username": ""}):
            rows.append({"config_id": "b", "config_data": {**DEVICE, "id": "b", **bad}})
            await lifecycle.startup_sync(state.runtime, core)
            rows.pop()
            apply.assert_not_awaited()
        await lifecycle.startup_sync(state.runtime, core)
    assert len(calls) == 4
    assert all(calls[0].headers[key] == value for key, value in HEADERS.items())
    apply.assert_awaited_once()
    assert apply.await_args.args[0].container_id == "owned"


@pytest.mark.parametrize("case", ["denied", "rotated", "offline", "duplicate"])
async def test_untrusted_restore_never_activates_mount(boundary, monkeypatch, tmp_path, case):
    _, apply = boundary
    path = tmp_path / "mounted.json"
    path.write_text(json.dumps({"container_id": "owned", "configs": [DEVICE], "generation": 99}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))

    def respond(request):
        if case == "offline":
            raise httpx.ConnectError("offline")
        if case == "rotated":
            monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "new-token")
        body = json.dumps([{"config_id": "a", "config_data": DEVICE}])
        if case == "duplicate":
            body = body.replace('{"id"', '{"containerId":"foreign","containerId":"owned","id"')
        return httpx.Response(403 if case == "denied" else 200, content=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as core:
        await lifecycle.startup_sync(state.runtime, core)
    apply.assert_not_awaited()
    assert state.runtime.process_state.current_generation is None
