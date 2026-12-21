import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_steam import lifespan as lifecycle
from piphi_network_steam import runtime
from piphi_network_steam.app import create_app

HEADERS = [("X-Container-Id", "owner"), ("X-PiPhi-Integration-Token", "test-only")]


@pytest.fixture(autouse=True)
def provision(monkeypatch):
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-only")


@pytest.mark.anyio
@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_incomplete_identity_blocks_startup_and_requests(monkeypatch, missing):
    monkeypatch.setenv(missing, " ")
    start = AsyncMock()
    monkeypatch.setattr(lifecycle, "startup_sync", start)
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/entities", headers=HEADERS)).status_code == 503
    with pytest.raises(RuntimeError, match="identity"):
        async with app.router.lifespan_context(app):
            pass
    start.assert_not_awaited()


@pytest.mark.anyio
async def test_exact_credentials_and_raw_scope_before_mutations():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        assert (await client.get("/entities", headers=HEADERS)).status_code == 200
        for headers in (
            HEADERS[:1], HEADERS[1:], HEADERS + HEADERS[:1], HEADERS + HEADERS[1:],
            [("X-Container-Id", "other"), HEADERS[1]],
        ):
            assert (await client.get("/entities", headers=headers)).status_code == 401
        for path, body in (
            ("/config", '{"container_id":"owner","containerId":"other"}'),
            ("/config/sync", '{"container_id":"owner","configs":[{"containerId":"other"}]}'),
            ("/command", '{"target":{"container_id":"other","container_id":"owner"}}'),
            ("/deconfigure", '{"config":{"containerId":"other"}}'),
            ("/configs/sync", '{"container_id":"owner","internalToken":"other","configs":[]}'),
        ):
            response = await client.post(path, headers=HEADERS, content=body)
            assert response.status_code == 403, path
            assert "test-only" not in response.text
        response = await client.get("/state?containerId=other&containerId=owner", headers=HEADERS)
        assert response.status_code == 403


@pytest.mark.anyio
async def test_foreign_snapshot_rejected_before_restore(monkeypatch, tmp_path):
    path = tmp_path / "foreign.json"
    path.write_text('{"container_id":"owner","containerId":"foreign","configs":[]}')
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    restore = AsyncMock()
    monkeypatch.setattr(type(lifecycle.runtime_module.starter), "rehydrate_configs", restore)
    with pytest.raises(PermissionError):
        await lifecycle.startup_sync(None, None)
    restore.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("scope", [
    '"container_id":"other"',
    '"containerId":"other","containerId":"owner"',
    '"metadata":[{"container_id":"other"}]',
])
async def test_core_rows_checked_before_projection(scope, monkeypatch):
    def respond(request):
        assert request.headers["X-Container-Id"] == "owner"
        config = '{"id":"a","steam_id":"76561198000000000","web_api_key":"test"}'
        return httpx.Response(200, content='[{' + scope + ',"config_data":' + config + '}]')

    apply = AsyncMock()
    monkeypatch.setattr(runtime, "apply_runtime_config_snapshot", apply)
    monkeypatch.setattr(runtime.runtime.auth, "container_id", "owner")
    monkeypatch.setattr(runtime.runtime.auth, "internal_token", "test-only")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(PermissionError):
            await lifecycle.startup_sync(runtime.runtime, client)
    apply.assert_not_awaited()


@pytest.mark.anyio
async def test_matching_core_row_reaches_snapshot(monkeypatch):
    def respond(request):
        config = {"id": "a", "steam_id": "76561198000000000", "web_api_key": "test"}
        return httpx.Response(200, json=[{"container_id": "owner", "config_data": config}])

    apply = AsyncMock()
    monkeypatch.setattr(runtime, "apply_runtime_config_snapshot", apply)
    monkeypatch.setattr(runtime.runtime.auth, "container_id", "owner")
    monkeypatch.setattr(runtime.runtime.auth, "internal_token", "test-only")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        await lifecycle.startup_sync(runtime.runtime, client)
    assert apply.await_args.args[0].configs[0].id == "a"


@pytest.mark.anyio
async def test_cancelled_startup_drains_polls_and_delivery_without_deconfigure(monkeypatch):
    tasks = []

    async def partial(**kwargs):
        runtime.config_sync.mark_generation(55)
        runtime.registry.set("a", {"steam_id": "private"})
        runtime.registry.recent_events.append({"event_type": "private"})
        runtime.poll_status["a"] = {}
        runtime.refresh_locks["a"] = asyncio.Lock()
        for _ in range(2):
            task = asyncio.create_task(asyncio.Event().wait())
            runtime.runtime.process_state.background_tasks.add(task)
            tasks.append(task)
        runtime.poll_tasks["a"] = tasks[0]
        raise asyncio.CancelledError

    delivery = AsyncMock()
    monkeypatch.setattr(type(runtime.starter), "rehydrate_configs", lambda self, **kw: partial(**kw))
    monkeypatch.setattr(runtime, "schedule_event_delivery", delivery)
    try:
        with pytest.raises(asyncio.CancelledError):
            async with lifecycle.lifespan(create_app()):
                pytest.fail("startup must not complete")
        assert len(tasks) == 2 and all(task.cancelled() for task in tasks)
        assert not runtime.poll_tasks and not runtime.poll_status and not runtime.refresh_locks
        assert not runtime.registry.entries and not runtime.registry.recent_events
        assert not runtime.runtime.process_state.background_tasks
        assert runtime.config_sync.get_current_generation() is None
        assert not runtime.runtime.auth.container_id and not runtime.runtime.auth.internal_token
        delivery.assert_not_called()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
