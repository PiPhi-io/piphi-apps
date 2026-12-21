import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from piphi_runtime_kit_python import schedule_telemetry_delivery

from piphi_network_huawei_solar import lifecycle, state
from piphi_network_huawei_solar.routes import config as config_routes
from piphi_network_huawei_solar.app import create_app
from piphi_network_huawei_solar.schemas import DeviceConfig


def _path(value: str) -> str:
    return value.replace("{config_id}", "example").replace("{device_id}", "example")


def test_only_health_is_public_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    app = create_app()
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    for route in app.routes:
        if not isinstance(route, APIRoute) or route.path == "/health":
            continue
        method = next(iter(route.methods - {"HEAD", "OPTIONS"}))
        assert client.request(method, _path(route.path)).status_code == 503
    assert client.get("/openapi.json").status_code == 503


def test_runtime_token_is_constant_time_guard(monkeypatch: pytest.MonkeyPatch, runtime_headers) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "solar-token")
    client = TestClient(create_app())
    assert client.get("/contract").status_code == 401
    assert (
        client.get("/contract", headers={"X-PiPhi-Integration-Token": "wrong"}).status_code == 401
    )
    assert (
        client.get("/contract", headers=runtime_headers).status_code
        == 200
    )


@pytest.mark.anyio
async def test_startup_rehydrates_core_configs(monkeypatch, tmp_path, runtime_headers) -> None:
    path = tmp_path / "configs.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    path.write_text('{"container_id":"container","configs":[{"id":"a","host":"127.0.0.1"}]}')
    apply_snapshot = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(lifecycle, "config_sync", SimpleNamespace(apply_snapshot=apply_snapshot))
    response = httpx.Response(200, request=httpx.Request("GET", "http://test"),
                              json=[{"container_id": "container", "config_id": "b", "active": True,
                                     "integration_id": "installed", "config_data": {"id": "draft", "host": "127.0.0.1"}}])
    client = SimpleNamespace(get=AsyncMock(return_value=response))
    await lifecycle.startup_sync(state.runtime, client)
    assert [call.kwargs["snapshot"].configs[0].id for call in apply_snapshot.await_args_list] == ["b"]
    assert all(call.kwargs["snapshot"].configs[0].container_id == "container"
               for call in apply_snapshot.await_args_list)
    assert client.get.await_args.kwargs["headers"] == runtime_headers


@pytest.mark.anyio
async def test_restore_checks_raw_local_and_core_scope_before_apply(monkeypatch, tmp_path, runtime_headers):
    path = tmp_path / "configs.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    path.write_text('{"containerId":"other","container_id":"container","configs":[]}')
    sync = AsyncMock()
    monkeypatch.setattr(lifecycle, "config_sync", SimpleNamespace(apply_snapshot=sync))
    monkeypatch.setattr(state.runtime.auth, "container_id", "container")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "solar-token")
    response = httpx.Response(200, request=httpx.Request("GET", "http://test"), content=(
        b'[{"config_data":{"id":"a","host":"127.0.0.1"}},'
        b'{"config_data":{"id":"b","host":"127.0.0.1","containerId":"other","containerId":"container"}}]'
    ))
    client = SimpleNamespace(get=AsyncMock(return_value=response))
    await lifecycle.startup_sync(state.runtime, client)
    client.get.assert_awaited_once()
    sync.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_no_auth_blocks_restore_and_requests(monkeypatch, tmp_path, runtime_headers, missing):
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.delenv(missing)
    monkeypatch.setattr(state.runtime.auth, "container_id", "container")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "solar-token")
    path = tmp_path / "configs.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    path.write_text('{"container_id":"container","configs":[]}')
    sync = AsyncMock()
    monkeypatch.setattr(lifecycle, "config_sync", SimpleNamespace(apply_snapshot=sync))
    client = SimpleNamespace(get=AsyncMock())
    await lifecycle.startup_sync(state.runtime, client)
    sync.assert_not_awaited()
    client.get.assert_not_awaited()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test") as api:
        assert (await api.get("/state?refresh=true", headers=runtime_headers)).status_code == 503


@pytest.mark.anyio
async def test_scope_checked_before_mutation_and_telemetry(monkeypatch, runtime_headers):
    monkeypatch.setattr(state.runtime.auth, "container_id", "unchanged")
    apply = AsyncMock()
    sync = AsyncMock(return_value={})
    monkeypatch.setattr(config_routes, "apply_config", apply)
    monkeypatch.setattr(config_routes, "config_sync", SimpleNamespace(apply_snapshot=sync))
    headers = list(runtime_headers.items())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test") as client:
        for bad in (headers[1:], headers + [headers[0]], headers + [headers[1]],
                    [("X-Container-Id", "other"), headers[1]]):
            assert (await client.get("/state", headers=bad)).status_code == 401
        for path, raw in (
            ("/config?containerId=other", '{"id":"a","host":"127.0.0.1"}'),
            ("/config", '{"id":"a","host":"127.0.0.1","container_id":"container","containerId":"other"}'),
            ("/config", '{"id":"a","host":"127.0.0.1","container_id":"other","container_id":"container"}'),
            ("/config/sync", '{"container_id":"container","configs":[{"id":"a","host":"127.0.0.1"},'
             '{"id":"b","host":"127.0.0.1","target":{"containerId":"other"}}]}'),
        ):
            response = await client.post(path, content=raw, headers={**runtime_headers, "Content-Type": "application/json"})
            assert response.status_code == 401, path
        apply.assert_not_awaited()
        sync.assert_not_awaited()
        response = await client.post("/config", json={"id": "a", "host": "127.0.0.1"}, headers=runtime_headers)
        assert response.status_code == 200
        assert apply.await_args.args[0].container_id == "container"
        monkeypatch.setattr(state, "read_sun2000", AsyncMock(side_effect=TimeoutError))
        monkeypatch.setattr(state.registry, "state_snapshots", {})
        monkeypatch.setattr(state, "refresh_locks", {})
        entry = state.make_entry(apply.await_args.args[0])
        monkeypatch.setitem(state.registry.entries, "a", entry)
        assert (await client.post("/telemetry/device/a/example", headers=runtime_headers)).status_code == 200
        assert state.runtime.auth.container_id == "unchanged"
        monkeypatch.delenv("PIPHI_CONTAINER_ID")
        await state.refresh_entry(entry)
        state.read_sun2000.assert_awaited_once()


@pytest.mark.anyio
async def test_bad_nested_scope_cannot_remove_live_config(monkeypatch, runtime_headers, offline_inverter):
    entry = state.make_entry(DeviceConfig(id="active", container_id="container", host="127.0.0.1"))
    monkeypatch.setitem(state.registry.entries, "active", entry)
    before = state.config_sync.get_current_generation()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test") as api:
        response = await api.post("/config/sync", headers=runtime_headers, json={
            "container_id": "container", "generation": 81, "configs": [
                {"id": "new", "host": "127.0.0.1"},
                {"id": "other", "host": "127.0.0.1", "containerId": "foreign"},
            ],
        })
    assert response.status_code == 401
    assert state.registry.get("active") is entry
    assert state.config_sync.get_current_generation() == before
    offline_inverter.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("status", [200, 409, 503])
async def test_mounted_device_never_activates_without_core_inventory(
    monkeypatch, tmp_path, runtime_headers, offline_inverter, status,
):
    path = tmp_path / "configs.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    cached = '{"container_id":"container","configs":[{"id":"withdrawn","host":"127.0.0.1"}]}'
    path.write_text(cached)
    monkeypatch.setattr(state.runtime.auth, "container_id", "container")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "solar-token")
    response = httpx.Response(status, request=httpx.Request("GET", "http://test"), json=[])
    try:
        await lifecycle.startup_sync(state.runtime, SimpleNamespace(get=AsyncMock(return_value=response)))
        offline_inverter.assert_not_awaited()
        assert not state.registry.ids()
        assert path.read_text() == cached
    finally:
        state.registry.remove("withdrawn")


@pytest.mark.anyio
async def test_empty_inventory_removes_active_and_fences_inflight_read(
    monkeypatch, runtime_headers, offline_inverter,
):
    monkeypatch.setattr(state.runtime.auth, "container_id", "container")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "solar-token")
    await state.apply_config(DeviceConfig(id="old", host="127.0.0.1", container_id="container"))
    entry = state.registry.get("old")
    response = httpx.Response(200, request=httpx.Request("GET", "http://test"), json=[])

    async def withdraw(*args):
        await lifecycle.startup_sync(state.runtime, SimpleNamespace(get=AsyncMock(return_value=response)))
        return SimpleNamespace(active_power_w=22, daily_yield_kwh=5)

    sent = []
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: sent.append(kw))
    offline_inverter.side_effect = withdraw
    try:
        await state.refresh_entry(entry)
        assert not state.registry.ids() and "old" not in state.registry.state_snapshots
        assert not sent
        await state.refresh_entry(entry)
        assert offline_inverter.await_count == 2
    finally:
        state.registry.remove("old")


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["container", "token"])
async def test_rotation_fences_registry_removal_and_queued_delivery(
    monkeypatch, runtime_headers, offline_inverter, change,
):
    sender = AsyncMock()
    monkeypatch.setattr(state, "schedule_telemetry_delivery", schedule_telemetry_delivery)
    monkeypatch.setattr(type(state.telemetry), "send_metrics", sender)
    await state.apply_config(DeviceConfig(id="private-id", host="127.0.0.1", container_id="container"))
    try:
        await asyncio.gather(*state.runtime.process_state.background_tasks)
        sender.assert_awaited_once()
        sender.reset_mock()
        await state.refresh_entry(state.registry.get("private-id"))
        if change == "container":
            monkeypatch.setenv("PIPHI_CONTAINER_ID", "new")
            runtime_headers["X-Container-Id"] = "new"
        else:
            monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "new")
            runtime_headers["X-PiPhi-Integration-Token"] = "new"
        await asyncio.gather(*state.runtime.process_state.background_tasks)
        sender.assert_not_awaited()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test",
                                     headers=runtime_headers) as api:
            for path in ("/state", "/entities", "/events", "/diagnostics"):
                response = await api.get(path)
                assert response.status_code == 503 and "private-id" not in response.text
            assert (await api.post("/deconfigure/private-id")).status_code == 503
        assert not await state.remove_config("private-id")
        await state.refresh_entry(state.registry.get("private-id"))
        assert offline_inverter.await_count == 2
    finally:
        state.registry.remove("private-id")


@pytest.mark.anyio
async def test_repeated_lifespan_isolates_registry_and_generation(monkeypatch, runtime_headers, offline_inverter):
    monkeypatch.setattr(lifecycle, "startup_sync", AsyncMock())
    async with lifecycle.lifespan(create_app()):
        await state.apply_config(DeviceConfig(id="old", host="127.0.0.1", container_id="container"))
        state.config_sync.mark_generation(8)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "next")
    async with lifecycle.lifespan(create_app()):
        assert not state.registry.ids() and not state.registry.recent_events
        assert not state.registry.state_snapshots and not state.refresh_locks
        assert state.config_sync.get_current_generation() is None
        await state.apply_config(DeviceConfig(id="next", host="127.0.0.1", container_id="next"))
        assert state.registry.ids() == ["next"]


@pytest.mark.anyio
@pytest.mark.parametrize("bad", [{"active": False}, {"integration_id": "foreign"}, {"container_id": "foreign"}])
async def test_inventory_owner_and_active_checked_before_first_read(
    monkeypatch, runtime_headers, offline_inverter, bad,
):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "installed")
    monkeypatch.setattr(state.runtime.auth, "container_id", "container")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "solar-token")
    row = {"config_id": "a", "container_id": "container", "integration_id": "installed",
           "active": True, "config_data": {"id": "draft", "host": "127.0.0.1"}}
    response = httpx.Response(200, request=httpx.Request("GET", "http://test"),
                              json=[row, {**row, "config_id": "b", **bad}])
    try:
        client = SimpleNamespace(get=AsyncMock(return_value=response))
        await lifecycle.startup_sync(state.runtime, client)
        client.get.assert_awaited_once()
        offline_inverter.assert_not_awaited()
    finally:
        for key in ("a", "b", "draft"):
            state.registry.remove(key)
