import asyncio
import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from test_runtime_slice import FakeClient

from piphi_network_daikin_onecta import lifecycle, state
from piphi_network_daikin_onecta.main import app
from piphi_network_daikin_onecta.routes import config

CONFIG = {"id": "one", "oauth_subject": "fixture", "access_token": "synthetic"}
HEADERS = {"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "test-token"}
pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("path", ["/config", "/config/sync", "restore", "/deconfigure"])
async def test_core_identity_delivery(monkeypatch, path):
    installed = str(uuid4())
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", installed)
    scope = {"container_id": "owned", "containerId": "owned",
             "integration_id": installed, "integrationId": installed}
    item = {**CONFIG, **scope, "config_id": "one", "configId": "one"}
    apply, sync, remove = AsyncMock(), AsyncMock(return_value={}), AsyncMock(return_value=True)
    monkeypatch.setattr(config, "apply_config", apply)
    monkeypatch.setattr(config, "remove_config", remove)
    monkeypatch.setattr(type(config.config_sync), "apply_snapshot", sync)
    if path == "restore":
        core = AsyncMock()
        core.get.return_value = httpx.Response(200, json=[{"config_id": "one", "config_data": item}])
        await lifecycle.startup_sync(lifecycle.runtime, core)
    else:
        body = {"/config": item, "/config/sync": {**scope, "configs": [item]},
                "/deconfigure": {"config": item}}[path]
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            assert (await c.post(path, json=body, headers=HEADERS)).status_code == 200
    if path == "/deconfigure":
        remove.assert_awaited_once_with("one")
        return
    if path == "/config":
        result = apply.await_args.args[0]
    else:
        sync.assert_awaited_once()
        result = sync.await_args.kwargs["snapshot"].configs[0]
    assert (result.config_id, result.container_id, result.integration_id) == ("one", "owned", installed)


async def test_core_identity_mismatch_is_atomic(monkeypatch):
    installed = str(uuid4())
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", installed)
    remove, sync = AsyncMock(return_value=True), AsyncMock(return_value={})
    monkeypatch.setattr(config, "remove_config", remove)
    monkeypatch.setattr(type(config.config_sync), "apply_snapshot", sync)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        for bad in ({"integrationId": "foreign"}, {"integration_id": installed, "integrationId": None},
                    {"accessToken": "synthetic"}, {"configId": "other"},
                    {"integrationID": installed}, {"container-id": "owned"}, {"access_token": "  "}):
            item = {**CONFIG, **bad}
            body = {"container_id": "owned", "configs": [item]}
            assert (await c.post("/config/sync", json=body, headers=HEADERS)).status_code in (401, 422)
            core = AsyncMock()
            core.get.return_value = httpx.Response(200, json=[{"config_id": "one", "config_data": item}])
            await lifecycle.startup_sync(lifecycle.runtime, core)
        for nested in ({"id": "other"}, {"configId": "other"}, None, {"integrationId": "foreign"}):
            body = {"config_id": "one", "config": nested}
            assert (await c.post("/deconfigure", json=body, headers=HEADERS)).status_code in (401, 422)
    remove.assert_not_awaited()
    sync.assert_not_awaited()


async def test_live_owner_change_requires_new_lifespan(monkeypatch):
    monkeypatch.setattr(lifecycle, "fetch_authorized_snapshot", AsyncMock(return_value=None))
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "first")
    async with app.router.lifespan_context(app):
        monkeypatch.setenv("PIPHI_INTEGRATION_ID", "second")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            assert (await c.get("/state", headers=HEADERS)).status_code == 503
    async with app.router.lifespan_context(app):
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "next")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            response = await c.get("/state", headers={**HEADERS, "X-Container-Id": "next"})
            assert response.status_code == 503


async def test_cancelled_restore_releases_clients_and_identity(monkeypatch):
    entered = asyncio.Event()

    class Client(FakeClient):
        async def fetch_devices(self):
            if self.token == "second":
                entered.set()
                await asyncio.Event().wait()
            return await super().fetch_devices()

    clients = []

    def create(token):
        clients.append(Client(token))
        return clients[-1]

    monkeypatch.setattr(state.runtime_data, "client_factory", create)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: None)
    rows = [{"config_id": key, "config_data": {
        "id": key, "oauth_subject": key, "access_token": key,
    }} for key in ("first", "second")]
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, json=rows)))

    async def serve():
        async with app.router.lifespan_context(app):
            pytest.fail("restore should still be pending")

    task = asyncio.create_task(serve())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert state.registry.ids() == ["first"]
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
    assert len(clients) == 2 and all(client.closed for client in clients)
    assert not state.runtime_data.configs and not state.registry.ids()
    assert not state.runtime.auth.internal_token


@pytest.mark.parametrize("status", [200, 403])
async def test_new_owner_cannot_inherit_restored_state(monkeypatch, status):
    installed = str(uuid4())
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", installed)
    monkeypatch.setattr(state.runtime_data, "client_factory", FakeClient)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: None)
    item = {**CONFIG, "integrationId": installed, "integration_id": installed}
    rows = [{"config_id": "one", "config_data": item, "runtime_delivery": {"desired_generation": 9}}]

    async def core(_client, request, **kwargs):
        if request.headers["X-Container-Id"] == "owned":
            return httpx.Response(200, json=rows, request=request)
        return httpx.Response(status, json=[], request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", core)
    async with app.router.lifespan_context(app):
        assert state.registry.ids() == ["one"]
        assert state.runtime.process_state.current_generation == 9
        assert state.registry.get("one")["integration_id"] == installed
        assert state.runtime_data.configs["one"].access_token.get_secret_value() == "synthetic"
        previous = state.runtime_data.clients["one"]
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "next")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "next-token")
    async with app.router.lifespan_context(app):
        assert not state.registry.ids()
        assert not state.registry.state_snapshots and not state.registry.recent_events
        assert state.runtime.process_state.current_generation is None
        assert previous.closed and not state.runtime_data.clients
        assert not state.runtime_data.configs and not state.runtime_data.locators
        assert not state.runtime_data.locks
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token


async def test_new_owner_cannot_replay_refresh(monkeypatch):
    monkeypatch.setattr(state.runtime_data, "client_factory", FakeClient)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: None)
    command = {"command": "refresh", "config_id": "one", "idempotency_key": uuid4().hex}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.post("/config", json=CONFIG, headers=HEADERS)).status_code == 200
        try:
            first = await c.post("/command", json=command, headers=HEADERS)
            assert first.json()["status"] == "success"
            assert (await c.post("/command", json=command, headers=HEADERS)).json()["replayed"]
        finally:
            await state.remove_config("one")
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "next")
        other = await c.post("/command", json=command, headers={**HEADERS, "X-Container-Id": "next"})
        assert other.json()["status"] == "failed" and "state" not in other.json()


@pytest.fixture
def auth(monkeypatch):
    auth = lifecycle.runtime.auth
    monkeypatch.setattr(auth, "container_id", "old")
    monkeypatch.setattr(auth, "internal_token", "cached")
    return auth


@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_no_bootstrap_from_request_or_cache(monkeypatch, auth, missing):
    monkeypatch.delenv(missing)
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/health")).status_code == 200
        assert (await c.get("/entities", headers=HEADERS)).status_code == 503
    core = AsyncMock()
    await lifecycle.startup_sync(lifecycle.runtime, core)
    core.get.assert_not_awaited()
    assert not auth.container_id and not auth.internal_token
    poll = AsyncMock()
    monkeypatch.setattr(lifecycle, "poll_accounts", poll)
    async with lifecycle.lifespan(app):
        poll.assert_not_called()


async def test_rejected_scopes_leave_auth_and_effects_untouched(monkeypatch, auth):
    apply = AsyncMock()
    sync = AsyncMock(return_value={})
    monkeypatch.setattr(config, "apply_config", apply)
    monkeypatch.setattr(type(config.config_sync), "apply_snapshot", sync)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        for key in HEADERS:
            for headers in (
                {k: v for k, v in HEADERS.items() if k != key},
                {**HEADERS, key: "wrong"},
                [*HEADERS.items(), (key, HEADERS[key])],
                {**HEADERS, key: HEADERS[key] + ",other"},
            ):
                assert (await c.post("/config", json=CONFIG, headers=headers)).status_code == 401
        for query in ("containerId=other", "container_id=owned&container_id=owned", "container_id=owned&containerId=owned"):
            assert (await c.get("/entities?" + query, headers=HEADERS)).status_code == 401
        for fields in (
            '"containerId":"other"', '"container_id":"owned","container_id":"owned"',
            '"configId":"other"', '"config_id":"one","configId":"other"',
            '"config_id":"other","config_id":"one"',
        ):
            body = json.dumps(CONFIG)[:-1] + "," + fields + "}"
            for path, raw in (
                ("/config", body),
                ("/config/sync", '{"container_id":"owned","configs":[' + body + "]}"),
            ):
                response = await c.post(path, content=raw, headers={**HEADERS, "Content-Type": "application/json"})
                assert response.status_code in (401, 422)
                assert "synthetic" not in response.text
        assert auth.resolve() == ("old", "cached")
        apply.assert_not_awaited()
        sync.assert_not_awaited()
        ok = await c.post("/config", json={**CONFIG, "configId": "one"}, headers=HEADERS)
        assert ok.status_code == 200
        assert apply.await_args.args[0].container_id == "owned"
        ok = await c.post("/config/sync", json={"containerId": "owned", "configs": [CONFIG]}, headers=HEADERS)
        assert ok.status_code == 200
        assert sync.await_args.kwargs["snapshot"].configs[0].container_id == "owned"


async def test_restore_requires_authorized_consistent_core_batch(monkeypatch, auth, tmp_path):
    sync = AsyncMock(return_value={})
    monkeypatch.setattr(type(lifecycle.config_sync), "apply_snapshot", sync)
    row = {"config_id": "one", "config_data": CONFIG, "runtime_delivery": {"desired_generation": 7}}
    cache = tmp_path / "cached.json"
    cache.write_text(json.dumps({"container_id": "owned", "configs": [CONFIG], "generation": 99}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(cache))
    core = AsyncMock()
    for status, rows in (
        (403, [row]), (200, [{**row, "containerId": "foreign"}]),
        (200, [{**row, "config_data": {**CONFIG, "configId": "other"}}]),
        (200, [row, row]), (200, [row, {"config_id": "bad"}]),
    ):
        core.get.return_value = httpx.Response(status, json=rows, request=httpx.Request("GET", "http://core"))
        await lifecycle.startup_sync(lifecycle.runtime, core)
        sync.assert_not_awaited()
    core.get.return_value = httpx.Response(200, json=[row])
    await lifecycle.startup_sync(lifecycle.runtime, core)
    assert core.get.await_args.kwargs["headers"] == HEADERS
    assert core.get.await_args.kwargs["params"] == {"container_id": "owned"}
    sync.assert_awaited_once()
    snapshot = sync.await_args.kwargs["snapshot"]
    assert snapshot.generation == 7
    assert snapshot.configs[0].container_id == "owned"
    assert auth.resolve() == ("owned", "test-token")
