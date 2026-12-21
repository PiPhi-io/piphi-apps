import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_midea_ac_lan import lifecycle, state
from piphi_network_midea_ac_lan.main import app
from piphi_network_midea_ac_lan.routes import config

TOKEN = "X-PiPhi-Integration-Token"
SCOPE = "X-Container-Id"
HEADERS = [(TOKEN, "unit-token"), (SCOPE, "unit")]
DEVICE = {"id": "desk", "host": "192.0.2.12"}


@pytest.fixture(autouse=True)
def identity(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(tmp_path / "untrusted.json"))
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "unit")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "unit-token")
    monkeypatch.setattr(state.runtime.auth, "container_id", "unit")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "unit-token")


@pytest.mark.anyio
@pytest.mark.parametrize("headers", [
    HEADERS[:1], [HEADERS[0], (SCOPE, "other")],
    HEADERS + [(TOKEN.lower(), "other")], HEADERS + [(SCOPE.lower(), "unit")],
])
async def test_headers_cannot_rebind_runtime(monkeypatch, headers):
    apply = AsyncMock()
    monkeypatch.setattr(config, "apply_config", apply)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/config", headers=headers, json={**DEVICE, "container_id": "other"})
    assert state.runtime.auth.resolve() == ("unit", "unit-token")
    assert response.status_code == 401
    apply.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("path,body", [
    ("/config", {**DEVICE, "containerId": "other"}),
    ("/config", {**DEVICE, "container_id": "unit", "containerId": "other"}),
    ("/config", {**DEVICE, "containerId": None}),
    ("/config", {**DEVICE, "config_id": "desk", "configId": "other"}),
    ("/config", {**DEVICE, "integration_id": "not-a-uuid"}),
    ("/config", {**DEVICE, "device_id": "a", "deviceId": "a"}),
    ("/config/sync", {"container_id": "unit", "internalToken": "unit-token", "internal_token": "unit-token"}),
    ("/config/sync", {"container_id": "other", "configs": []}),
    ("/config/sync", {"container_id": "unit", "internalToken": "foreign"}),
    ("/config/sync", {"container_id": "unit", "configs": [DEVICE, {**DEVICE, "containerId": "other"}]}),
])
async def test_scope_checked_before_apply_or_reconcile(monkeypatch, path, body):
    apply = AsyncMock()
    sync = AsyncMock(return_value={})
    monkeypatch.setattr(config, "apply_config", apply)
    monkeypatch.setattr(config, "config_sync", SimpleNamespace(apply_snapshot=sync))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(path, headers=HEADERS, json=body)
    assert response.status_code in (400, 403)
    assert "foreign" not in response.text
    apply.assert_not_awaited()
    sync.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/config", "/config/sync", "/deconfigure"])
async def test_core_identity(monkeypatch, path):
    installed = "59193682-6234-4d4e-92ee-774c5c4d84f8"
    other = "59193682-6234-4d4e-92ee-774c5c4d84f9"
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", installed)
    apply, remove = AsyncMock(), AsyncMock(return_value=True)
    monkeypatch.setattr(config, "apply_config", apply)
    monkeypatch.setattr(config, "remove_config", remove)

    def body(row):
        if path == "/config/sync":
            return {"container_id": "unit", "integration_id": installed, "configs": [row]}
        return {"config": row} if path == "/deconfigure" else row

    row = {**DEVICE, "config_id": "desk", "container_id": "unit", "integration_id": installed}
    aligned = {**row, "configId": "desk", "containerId": "unit", "integrationId": installed}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as client:
        response = await client.post(path, json=body(aligned))
        assert response.status_code == 200
        if path == "/deconfigure":
            remove.assert_awaited_once_with("desk")
        else:
            apply.assert_awaited_once()
            assert apply.await_args.args[0].integration_id == installed
        apply.reset_mock()
        remove.reset_mock()
        bad = [body({**row, "integration_id": other}), body({**aligned, "integrationId": other})]
        if path == "/config/sync":
            bad.append({**body(row), "integration_id": other})
        if path == "/deconfigure":
            bad.append({**body(row), "config_id": "different"})
        for payload in bad:
            assert (await client.post(path, json=payload)).status_code in (400, 403)
        raw = response.request.content.replace(b'"configId":', b'"configId":"desk","configId":')
        assert (await client.post(path, content=raw, headers={"Content-Type": "application/json"})).status_code == 400
        apply.assert_not_awaited()
        remove.assert_not_awaited()


@pytest.mark.anyio
async def test_core_identity_dual_deconfigure(monkeypatch):
    key = "59193682-6234-4d4e-92ee-774c5c4d84f1"
    installed = "59193682-6234-4d4e-92ee-774c5c4d84f8"
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", installed)
    remove = AsyncMock(return_value=True)
    monkeypatch.setattr(config, "remove_config", remove)
    nested = {**DEVICE, "id": key, "config_id": key, "container_id": "unit", "integration_id": installed}
    body = {"config_id": key, "config": nested}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as client:
        for invalid in [
            {**body, "id": key}, {**body, "configId": "other"}, {**body, "config": {}},
            {**body, "config": {**nested, "id": "other"}}, {**body, "config": {**nested, "container_id": "other"}},
        ]:
            assert (await client.post("/deconfigure", json=invalid)).status_code == 400
        remove.assert_not_awaited()
        assert (await client.post("/deconfigure", json=body)).status_code == 200
        remove.assert_awaited_once_with(key)


@pytest.mark.anyio
@pytest.mark.parametrize("extra", [{}, {"id": []}, {"id": None}, {"config_id": 1},
                                   {"id": "other"}, {"configId": "other"}, {"containerId": "other"},
                                   {"integrationId": "59193682-6234-4d4e-92ee-774c5c4d84f9"}])
async def test_core_identity_recovery(monkeypatch, extra):
    key = "59193682-6234-4d4e-92ee-774c5c4d84f1"
    installed = "59193682-6234-4d4e-92ee-774c5c4d84f8"
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", installed)
    apply, remove = AsyncMock(), AsyncMock()
    monkeypatch.setattr(lifecycle, "apply_config", apply)
    monkeypatch.setattr(lifecycle, "remove_config", remove)
    monkeypatch.setattr(lifecycle, "registry", SimpleNamespace(ids=lambda: ["old"]))
    row = {"config_id": key, "container_id": "unit", "integration_id": installed,
           "config_data": {"host": DEVICE["host"], **extra}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[row]))) as client:
        await lifecycle.startup_sync(state.runtime, client)
    if extra:
        apply.assert_not_awaited()
        remove.assert_not_awaited()
    else:
        apply.assert_awaited_once()
        item = apply.await_args.args[0]
        assert (item.id, item.config_id, item.container_id, item.integration_id) == (key, key, "unit", installed)


@pytest.mark.anyio
async def test_core_identity_invalid_device_preserves_registry_and_valid_sibling(monkeypatch):
    apply, remove = AsyncMock(), AsyncMock()
    monkeypatch.setattr(lifecycle, "apply_config", apply)
    monkeypatch.setattr(lifecycle, "remove_config", remove)
    monkeypatch.setattr(lifecycle, "registry", SimpleNamespace(ids=lambda: ["old"]))
    rows = [
        {"config_id": "desk", "config_data": {**DEVICE, "config_id": "desk"}},
        {"config_id": "bad", "config_data": {"id": "bad", "config_id": "bad", "host": []}},
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as client:
        await lifecycle.startup_sync(state.runtime, client)
    remove.assert_not_awaited()
    apply.assert_awaited_once()
    assert apply.await_args.args[0].id == "desk"


@pytest.mark.anyio
async def test_config_inherits_environment_scope(monkeypatch):
    apply = AsyncMock()
    monkeypatch.setattr(config, "apply_config", apply)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/config", headers=HEADERS, json=DEVICE)
    assert response.status_code == 200
    assert apply.await_args.args[0].container_id == "unit"


@pytest.mark.anyio
@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_incomplete_auth_prevents_restore_and_managed_access(monkeypatch, missing):
    monkeypatch.delenv(missing)
    client = AsyncMock()
    await lifecycle.startup_sync(state.runtime, client)
    client.get.assert_not_awaited()
    monkeypatch.setattr(lifecycle, "runtime_lifespan", lambda *a, **kw: pytest.fail("started SDK"))
    async with lifecycle.lifespan(app):
        pass
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/entities", headers=HEADERS)).status_code == 503


@pytest.mark.anyio
@pytest.mark.parametrize("bad", [
    '"container_id":"other","container_id":"unit"',
    '"containerId":"other","container_id":"unit"',
    '"internalToken":"other"', '"containerId":"other"',
])
async def test_startup_checks_raw_core_before_reconcile(monkeypatch, bad):
    apply = AsyncMock()
    monkeypatch.setattr(lifecycle, "apply_config", apply)
    body = ('[{"config_data":{"id":"a","host":"192.0.2.1"}},'
            '{"config_data":{"id":"b","host":"192.0.2.2",' + bad + '}}]')
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body))) as client:
        await lifecycle.startup_sync(state.runtime, client)
    apply.assert_not_awaited()


@pytest.mark.anyio
async def test_mounted_snapshot_cannot_start_devices(monkeypatch, tmp_path):
    (tmp_path / "untrusted.json").write_text(
        '{"container_id":"unit","containerId":"other","configs":[{"id":"a","host":"192.0.2.1"}]}'
    )
    apply = AsyncMock()
    monkeypatch.setattr(lifecycle, "apply_config", apply)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        await lifecycle.startup_sync(state.runtime, client)
    apply.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("failure", [ConnectionError("offline"), asyncio.CancelledError()])
async def test_startup_isolates_device_failure_but_not_cancellation(monkeypatch, failure):
    apply = AsyncMock(side_effect=[failure, None])
    monkeypatch.setattr(lifecycle, "apply_config", apply)
    rows = [{"config_data": {**DEVICE, "id": key}} for key in ("a", "b")]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as client:
        if isinstance(failure, asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await lifecycle.startup_sync(state.runtime, client)
            assert apply.await_count == 1
        else:
            await lifecycle.startup_sync(state.runtime, client)
            assert [call.args[0].id for call in apply.await_args_list] == ["a", "b"]


@pytest.mark.anyio
@pytest.mark.parametrize("cancel_startup", [True, False])
async def test_lifespan_closes_connected_clients(monkeypatch, cancel_startup):
    from conftest import DefaultFakeClient

    first = DefaultFakeClient()
    second = DefaultFakeClient()
    blocked = asyncio.Event()

    async def pending_refresh():
        blocked.set()
        await asyncio.Event().wait()

    second.refresh = pending_refresh
    devices = {"desk": DEVICE}
    if cancel_startup:
        devices["other"] = {**DEVICE, "id": "other", "host": "192.0.2.13"}
    monkeypatch.setattr(lifecycle, "fetch_core_configs", AsyncMock(return_value=devices))
    monkeypatch.setattr(state.runtime_data, "connector", AsyncMock(side_effect=[first, second]))
    monkeypatch.setattr(state, "_publish_telemetry", lambda *_: None)

    async with asyncio.timeout(5):
        if cancel_startup:
            context = app.router.lifespan_context(app)
            entering = asyncio.create_task(context.__aenter__())
            await blocked.wait()
            assert state.runtime_data.clients["desk"] is first
            entering.cancel()
            with pytest.raises(asyncio.CancelledError):
                await entering
        else:
            async with app.router.lifespan_context(app):
                assert state.runtime_data.clients["desk"] is first
                assert not first.closed
    assert first.closed and not state.runtime_data.clients
    if cancel_startup:
        assert second.closed
    assert state.runtime.process_state.core_http_client is None


@pytest.mark.anyio
async def test_repeated_json_scope_and_token_only_spoof(monkeypatch):
    apply = AsyncMock()
    monkeypatch.setattr(config, "apply_config", apply)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        body = '{"id":"a","host":"192.168.1.12","containerId":"other","containerId":"unit"}'
        response = await client.post("/config", headers=[*HEADERS, ("Content-Type", "application/json")], content=body)
        assert response.status_code == 400
        monkeypatch.delenv("PIPHI_CONTAINER_ID")
        monkeypatch.setenv("PIPHI_RUNTIME_MODE", "manual")
        assert (await client.post("/config", headers=HEADERS, json=DEVICE)).status_code == 401
        response = await client.post("/config", headers=HEADERS[:1], json={**DEVICE, "containerId": "other"})
        assert response.status_code == 400
    apply.assert_not_awaited()
