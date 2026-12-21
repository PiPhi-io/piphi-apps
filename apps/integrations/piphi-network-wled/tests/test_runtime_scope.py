import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import httpx
import pytest

from piphi_network_wled import lifecycle, state
from piphi_network_wled.main import app
from piphi_network_wled.routes import config

TOKEN = "X-PiPhi-Integration-Token"
SCOPE = "X-Container-Id"
HEADERS = [(TOKEN, "unit-token"), (SCOPE, "unit")]
DEVICE = {"id": "desk", "host": "192.168.1.12"}


@pytest.fixture(autouse=True)
def identity(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(tmp_path / "untrusted.json"))
    monkeypatch.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(state.registry, "entries", {})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state, "persisted_state", {})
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
    monkeypatch.setattr(lifecycle, "restore_runtime_state", AsyncMock())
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
    monkeypatch.setattr(lifecycle, "restore_runtime_state", AsyncMock())
    rows = [
        {"config_id": "desk", "config_data": {**DEVICE, "config_id": "desk"}},
        {"config_id": "bad", "config_data": {"id": "bad", "config_id": "bad", "host": []}},
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as client:
        await lifecycle.startup_sync(state.runtime, client)
    remove.assert_not_awaited()
    apply.assert_awaited_once()
    assert apply.await_args.args[0].id == "desk"


async def test_review_partial_inventory_preserves_omitted_pending_key(fake_client, monkeypatch):
    monkeypatch.setattr(state, "_start_tasks", lambda entry: None)
    monkeypatch.setattr(state, "_ensure_websocket_task", lambda entry: None)
    monkeypatch.setattr(state, "append_runtime_event", lambda *a, **kw: None)

    async def startup(*devices):
        rows = [{"config_id": d["id"], "config_data": d} for d in devices]
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=rows))
        async with httpx.AsyncClient(transport=transport) as client:
            await lifecycle.startup_sync(state.runtime, client)

    await startup(DEVICE)
    entry = state.registry.get("desk")
    entry["client"].segment = AsyncMock(side_effect=TimeoutError)
    args = (entry["device_id"] + "-segment-0", "set_power", {"on": False})
    with pytest.raises(state.UnknownWrite):
        await state.execute_command(entry, *args, idempotency_key="pending")
    state.registry.remove("desk")
    state.persisted_state.clear()
    await startup({"id": "broken", "host": []}, {"id": "other", "host": "192.168.1.14"})
    assert state.registry.ids() == ["other"]
    assert state.load_state()["desk"]["receipts"]
    await startup(DEVICE)
    restored = state.registry.get("desk")
    with pytest.raises(state.UnknownWrite):
        await state.execute_command(restored, *args, idempotency_key="pending")
    assert not restored["client"].calls
    await startup()
    assert not state.load_state()


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", ["offline", "wrong_mac", "container", "integration", "absent", "remove", "sync"])
async def test_inactive_cache_across_cold_restarts(fake_client, monkeypatch, outcome):
    from conftest import load_device_family

    installed = "59193682-6234-4d4e-92ee-774c5c4d84f8"
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", installed)
    monkeypatch.setattr(state, "append_runtime_event", lambda *a, **kw: None)
    sibling = {"id": "sibling", "host": "192.168.1.13"}
    fake_client.devices[sibling["host"]] = load_device_family("esp32")

    async def cold():
        for key in list(state.registry.ids()):
            await state._stop_tasks(state.registry.get(key))
            state.registry.remove(key)
        state.registry.state_snapshots.clear()
        state.persisted_state.clear()

    async def startup(*devices):
        rows = [{"config_id": d["id"], "config_data": d} for d in devices]
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as client:
            await lifecycle.startup_sync(state.runtime, client)

    try:
        await startup(DEVICE)
        original = state.load_state()["desk"]
        await cold()
        if outcome == "container":
            monkeypatch.setenv("PIPHI_CONTAINER_ID", "another")
        if outcome == "integration":
            monkeypatch.setenv("PIPHI_INTEGRATION_ID", "59193682-6234-4d4e-92ee-774c5c4d84f9")
        await startup({**DEVICE, "host": []}, sibling)
        assert state.registry.ids() == ["sibling"]
        if outcome in {"absent", "remove", "sync"}:
            assert state.load_state()["desk"] == original
        await state.remove_config("sibling")
        assert not state.registry.ids()
        if outcome in {"container", "integration"}:
            assert "desk" not in state.load_state()
            return
        if outcome in {"absent", "remove", "sync"}:
            assert state.load_state()["desk"] == original
        if outcome == "remove":
            await state.remove_config("desk")
        elif outcome == "sync":
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                monkeypatch.setattr(state.runtime.process_state, "current_generation", 2)
                body = {"container_id": "unit", "configs": []}
                stale = await client.post("/config/sync", headers=HEADERS, json={**body, "generation": 1})
                assert stale.json()["status"] == "stale_ignored"
                assert state.load_state()["desk"] == original
                response = await client.post("/config/sync", headers=HEADERS, json=body)
                assert response.status_code == 200
        await cold()
        if outcome == "absent":
            await startup()
        if outcome in {"absent", "remove", "sync"}:
            assert not state.load_state()
        if outcome == "wrong_mac":
            fake_client.devices[DEVICE["host"]] = load_device_family("esp8266")
        else:
            fake_client.errors[DEVICE["host"]] = OSError("offline")
        await startup(DEVICE)
        if outcome == "offline":
            entry = state.registry.get("desk")
            assert entry["status"] == "unavailable"
            assert entry["mac"] == original["mac"] and entry["last_good"] == original["last_good"]
        else:
            assert not state.registry.ids()
    finally:
        await cold()


@pytest.mark.anyio
@pytest.mark.parametrize("action", ["remove", "reapply", "sibling", "empty", "foreign"])
async def test_inactive_cache_after_unavailable_core(fake_client, monkeypatch, action):
    from conftest import load_device_family

    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "59193682-6234-4d4e-92ee-774c5c4d84f8")
    monkeypatch.setattr(state, "append_runtime_event", lambda *a, **kw: None)
    sibling = {"id": "sibling", "host": "192.168.1.13"}
    fake_client.devices[sibling["host"]] = load_device_family("esp32")

    async def cold():
        for key in list(state.registry.ids()):
            await state._stop_tasks(state.registry.get(key))
            state.registry.remove(key)
        state.registry.state_snapshots.clear()
        state.persisted_state.clear()

    async def startup(status):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=[]))) as client:
            await lifecycle.startup_sync(state.runtime, client)
        assert not state.registry.ids() and not state.registry.state_snapshots

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as client:
            for device in (DEVICE, sibling):
                assert (await client.post("/config", json=device)).status_code == 200
            saved = state.load_state()
            await cold()
            if action == "foreign":
                monkeypatch.setenv("PIPHI_INTEGRATION_ID", "59193682-6234-4d4e-92ee-774c5c4d84f9")
            await startup(200 if action == "empty" else 503)
            if action == "empty":
                assert state.load_state() == {}
                return
            assert state.load_state() == saved
            if action in {"remove", "foreign"}:
                response = await client.post("/deconfigure", json={"config_id": "desk"})
                assert response.json()["removed"] is (action == "remove")
                if action == "foreign":
                    assert not state.persisted_state and state.load_state() == saved
                    return
            elif action == "reapply":
                fake_client.devices[DEVICE["host"]] = load_device_family("esp8266")
                with pytest.raises(ValueError, match="hardware identity"):
                    await client.post("/config", json=DEVICE)
                assert not state.registry.ids()
            else:
                assert (await client.post("/config", json=sibling)).status_code == 200
            await cold()
            await startup(503)
            if action == "remove":
                assert state.load_state() == {"sibling": saved["sibling"]}
            else:
                assert state.load_state()["desk"] == saved["desk"]
            assert state.persisted_state == state.load_state()
    finally:
        await cold()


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
    restore = AsyncMock()
    monkeypatch.setattr(lifecycle, "restore_runtime_state", restore)
    client = AsyncMock()
    await lifecycle.startup_sync(state.runtime, client)
    client.get.assert_not_awaited()
    restore.assert_not_awaited()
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
    body = ('[{"config_data":{"id":"a","host":"192.168.1.1"}},'
            '{"config_data":{"id":"b","host":"192.168.1.2",' + bad + '}}]')
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=body))) as client:
        await lifecycle.startup_sync(state.runtime, client)
    apply.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("ids", [[], ["current"]])
async def test_core_retires_absent_polls_and_never_starts_mounted_devices(monkeypatch, tmp_path, ids):
    (tmp_path / "untrusted.json").write_text(
        '{"container_id":"unit","containerId":"other","configs":[{"id":"cached","host":"192.168.1.1"}]}'
    )
    apply = AsyncMock()
    monkeypatch.setattr(lifecycle, "apply_config", apply)
    monkeypatch.setattr(state, "append_runtime_event", lambda *a, **kw: None)
    poll = asyncio.create_task(asyncio.Event().wait())
    state.registry.set("removed", {"config_id": "removed", "command_lock": asyncio.Lock(),
                                   "client": AsyncMock(), "poll_task": poll})
    rows = [{"config_data": {**DEVICE, "id": key}} for key in ids]
    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=rows))) as client:
            await lifecycle.startup_sync(state.runtime, client)
        assert [call.args[0].id for call in apply.await_args_list] == ids
        assert poll.cancelled() and state.registry.get("removed") is None
    finally:
        poll.cancel()
        await asyncio.gather(poll, return_exceptions=True)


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
async def test_lifespan_stops_poll_and_websocket(fake_client, monkeypatch, cancel_startup):
    from conftest import load_device_family

    listening = asyncio.Event()
    blocked = asyncio.Event()

    class Client(fake_client):
        async def update(self):
            if self.host == DEVICE["host"]:
                return load_device_family("esp32")
            blocked.set()
            await asyncio.Event().wait()

        async def listen(self, callback):
            listening.set()
            await asyncio.Event().wait()

    devices = {"desk": DEVICE}
    if cancel_startup:
        devices["other"] = {**DEVICE, "id": "other", "host": "192.168.1.13"}
    monkeypatch.setattr(lifecycle, "fetch_core_configs", AsyncMock(return_value=devices))
    monkeypatch.setattr(state, "client_factory", Client)
    try:
        async with asyncio.timeout(5):
            if cancel_startup:
                context = app.router.lifespan_context(app)
                entering = asyncio.create_task(context.__aenter__())
                await blocked.wait()
                await listening.wait()
                entry = state.registry.get("desk")
                assert entry["client"].connected
                entering.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await entering
            else:
                async with app.router.lifespan_context(app):
                    await listening.wait()
                    entry = state.registry.get("desk")
                    assert entry["client"].connected
        assert entry["poll_task"].cancelled()
        assert entry["ws_task"].cancelled()
        assert not entry["client"].connected
        assert state.runtime.process_state.core_http_client is None
    finally:
        for entry in state.registry.entries.values():
            await state._stop_tasks(entry)


@pytest.fixture
def device_http(monkeypatch):
    """Observe the owning adapter's session, not the temporary vendor reader."""
    from conftest import FIXTURES

    raw = json.loads((FIXTURES / "rgb.json").read_text(encoding="utf-8"))
    responses = {
        "/json": raw,
        "/json/si": raw,
        "/presets.json": json.loads((FIXTURES / "presets.json").read_text(encoding="utf-8")),
        "/json/effects": raw["effects"],
        "/json/palettes": raw["palettes"],
        "/json/fxdata": [],
        "/json/cfg": {},
    }
    wire = SimpleNamespace(sessions=[], started=asyncio.Event(), outcome="success")

    @asynccontextmanager
    async def request(session, method, url, **kwargs):
        assert method == "GET" and url.host == DEVICE["host"] and url.port == 80
        assert kwargs["allow_redirects"] is False and not session.closed
        if session not in wire.sessions:
            session.close = AsyncMock(wraps=session.close)
            wire.sessions.append(session)
        wire.started.set()
        if wire.outcome == "cancel":
            await asyncio.Event().wait()
        if wire.outcome == "error":
            raise aiohttp.ServerDisconnectedError()
        yield SimpleNamespace(
            status=200,
            headers={"Content-Type": "application/json"},
            read=AsyncMock(return_value=json.dumps(responses[url.path]).encode()),
        )

    monkeypatch.setattr(aiohttp.ClientSession, "request", request)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", AsyncMock(side_effect=AssertionError("network")))
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: None)
    monkeypatch.setattr(state, "append_runtime_event", lambda *a, **kw: None)
    return wire


@pytest.mark.anyio
@pytest.mark.parametrize("outcome", ["cancel", "error", "identity", "success"])
async def test_candidate_releases_vendor_session_once(device_http, outcome):
    from piphi_network_wled.schemas import DeviceConfig

    device_http.outcome = outcome
    if outcome == "identity":
        state.persisted_state["desk"] = {"mac": "112233445566"}
    async with asyncio.timeout(3):
        task = asyncio.create_task(state.apply_config(DeviceConfig(**DEVICE)))
        if outcome == "cancel":
            await device_http.started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        elif outcome == "success":
            await task
            device_http.sessions[0].close.assert_not_awaited()
            await state.remove_config("desk")
        else:
            with pytest.raises(ValueError if outcome == "identity" else ConnectionError):
                await task
    assert state.registry.get("desk") is None
    (session,) = device_http.sessions
    session.close.assert_awaited_once_with()
    assert session.closed


@pytest.mark.anyio
async def test_offline_restore_releases_failed_session_before_retry(device_http):
    from piphi_network_wled.schemas import DeviceConfig

    device_http.outcome = "error"
    state.persisted_state["desk"] = {"mac": "aabbccddeeff"}
    await state.apply_config(DeviceConfig(**DEVICE), restored=True, allow_unavailable=True)
    try:
        (failed,) = device_http.sessions
        failed.close.assert_awaited_once_with()
        assert failed.closed
        entry = state.registry.get("desk")
        assert entry["status"] == "unavailable"
        assert entry["client"].last_observation is None
        device_http.outcome = "success"
        await state.refresh_entry(entry)
        assert entry["status"] == "available"
        assert entry["client"].last_observation["info"]["mac"] == "aabbccddeeff"
        _, recovered = device_http.sessions
        recovered.close.assert_not_awaited()
    finally:
        await state.remove_config("desk")
    failed.close.assert_awaited_once_with()
    recovered.close.assert_awaited_once_with()
    assert recovered.closed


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
