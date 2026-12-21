import json
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from piphi_network_sonoff_lan import lifecycle, state
from piphi_network_sonoff_lan.main import app
from piphi_network_sonoff_lan.routes import config

CONFIG = {"id": "one", "host": "192.168.1.2", "diy_device_id": "100000140e"}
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
                    {"integrationID": installed}, {"container-id": "owned"}, {"internal-token": "bad"}):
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


@pytest.mark.parametrize("path", ["/config", "/config/sync"])
@pytest.mark.parametrize("change, expected", [("owner", 503), ("replacement", 409)])
async def test_obsolete_apply_cannot_report_success(monkeypatch, path, change, expected):
    monkeypatch.setattr(lifecycle, "fetch_authorized_snapshot", AsyncMock(return_value=None))
    deliveries = []
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: deliveries.append(kw))
    replacement = {"config_id": "one", "alias": "replacement"}

    async def read(*args):
        if change == "owner":
            monkeypatch.setenv("PIPHI_CONTAINER_ID", "next")
        else:
            state.registry.set("one", replacement)
            state.registry.update_state("one", {"switch_on": False})
        return True

    monkeypatch.setattr(state, "read_switch_state", read)
    payload = CONFIG if path == "/config" else {
        "container_id": "owned", "generation": 7, "configs": [CONFIG],
    }
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            response = await c.post(path, json=payload, headers=HEADERS)
        assert (response.status_code, len(state.registry.recent_events)) == (expected, 0)
        assert not deliveries and state.runtime.process_state.current_generation is None
        if change == "owner":
            assert not state.registry.ids() and not state.registry.state_snapshots
        else:
            assert state.registry.get("one") is replacement
            assert replacement["latest_state"]["switch_on"] is False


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


@pytest.mark.parametrize("status", [200, 403])
async def test_new_owner_cannot_inherit_restored_state(monkeypatch, status):
    installed = str(uuid4())
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", installed)
    read = AsyncMock(return_value=True)
    monkeypatch.setattr(state, "read_switch_state", read)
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
        assert state.registry.state_snapshots["one"]["state"]["switch_on"]
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "next")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "next-token")
    async with app.router.lifespan_context(app):
        assert not state.registry.ids()
        assert not state.registry.state_snapshots and not state.registry.recent_events
        assert not state.refresh_locks
        assert state.runtime.process_state.current_generation is None
        read.assert_awaited_once()
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token


async def test_new_owner_cannot_replay_refresh(monkeypatch):
    monkeypatch.setattr(state, "read_switch_state", AsyncMock(return_value=True))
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
        assert other.json()["status"] == "failed" and "switch_on" not in other.json()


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
    monkeypatch.setattr(lifecycle, "poll_diy_devices", poll)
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
                assert "100000140e" not in response.text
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
