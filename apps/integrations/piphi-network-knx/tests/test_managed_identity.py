import asyncio
import json
import os
from unittest.mock import AsyncMock

import httpx
import pytest
from piphi_runtime_kit_python import AutomationActionResult, SQLiteAutomationIdempotencyStore

from piphi_network_knx import lifecycle
from piphi_network_knx.app import create_app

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
            ("/config/sync", '{"container_id":"owner","internalToken":"other","configs":[]}'),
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
    monkeypatch.setattr(lifecycle.manager, "restore", restore)
    with pytest.raises(PermissionError):
        await lifecycle.startup_sync(None, None)
    restore.assert_not_awaited()


@pytest.mark.anyio
async def test_foreign_local_config_never_connects(fake_knx):
    from test_runtime import CONFIG

    lifecycle.manager.persistence_path.write_text(
        json.dumps({"container_id": "foreign", "configs": [CONFIG]})
    )
    await lifecycle.manager.restore()
    assert not fake_knx.instances


@pytest.mark.anyio
@pytest.mark.parametrize("scope", [
    '"container_id":"other"',
    '"containerId":"other","containerId":"owner"',
    '"metadata":[{"container_id":"other"}]',
])
async def test_core_rows_checked_before_projection(scope, fake_knx, monkeypatch):
    from test_runtime import CONFIG

    def respond(request):
        assert request.headers["X-Container-Id"] == "owner"
        rows = '[{' + scope + ',"config_data":' + json.dumps(CONFIG) + '}]'
        return httpx.Response(200, content=rows)

    auth = lifecycle.runtime.auth
    monkeypatch.setattr(auth, "container_id", "owner")
    monkeypatch.setattr(auth, "internal_token", "test-only")
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        try:
            with pytest.raises(PermissionError):
                await lifecycle.startup_sync(lifecycle.runtime, client)
        finally:
            await lifecycle.manager.stop_all()
    assert not fake_knx.instances


@pytest.mark.anyio
async def test_cancelled_startup_stops_sessions_and_clears_owner(monkeypatch, fake_knx):
    from test_runtime import CONFIG

    async def partial(**kwargs):
        lifecycle.config_sync.mark_generation(55)
        await lifecycle.manager.apply(lifecycle.DeviceConfig.model_validate(CONFIG), persist=False)
        raise asyncio.CancelledError

    monkeypatch.setattr(lifecycle, "rehydrate_runtime_configs", partial)
    with pytest.raises(asyncio.CancelledError):
        async with lifecycle.lifespan(create_app()):
            pytest.fail("startup must not complete")
    assert not fake_knx.instances[0].connected
    assert not lifecycle.manager.sessions
    assert not lifecycle.registry.entries
    assert not lifecycle.registry.state_snapshots
    assert not lifecycle.registry.recent_events
    assert lifecycle.config_sync.get_current_generation() is None
    assert not lifecycle.runtime.auth.container_id
    assert not lifecycle.runtime.auth.internal_token


@pytest.mark.anyio
async def test_ledger_retains_legacy_claims_and_never_replays_across_owners(fake_knx, monkeypatch):
    from test_runtime import CONFIG

    legacy = SQLiteAutomationIdempotencyStore(os.environ["PIPHI_AUTOMATION_LEDGER_PATH"])
    await legacy.put("write_datapoint:legacy", AutomationActionResult.success(private="canary"))
    assert await legacy.claim("write_datapoint:pending")
    body = {"command": "write_datapoint", "config_id": "office",
            "params": {"datapoint_id": "light", "value": True}}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test", headers=HEADERS
    ) as client:
        assert (await client.post("/config", json=CONFIG)).status_code == 200
        device = fake_knx.instances[0]

        async def send(key):
            headers = {"X-PiPhi-Idempotency-Key": key}
            return await client.post("/command", json=body, headers=headers)

        assert (await send("sent")).json()["accepted"]
        assert (await send("sent")).json()["replayed"]
        device.fail_write = TimeoutError("owner-only failure")
        assert (await send("unknown")).json()["status"] == "failed"
        device.fail_write = None
        assert (await send("unknown")).json()["retryable"] is False
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "replacement")
        client.headers["X-Container-Id"] = "replacement"
        for key in ("legacy", "pending", "sent", "unknown"):
            denied = await send(key)
            assert denied.status_code == 409
            assert "canary" not in denied.text and "owner-only" not in denied.text
        assert device.writes == [("light", True)]
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
        client.headers["X-Container-Id"] = "owner"
        assert (await send("sent")).json()["replayed"]
        assert device.writes == [("light", True)]
    assert (await legacy.get("write_datapoint:pending")).metadata["delivery_status"] == "ambiguous"


@pytest.mark.anyio
async def test_interrupted_write_remains_reserved_on_restart(fake_knx, monkeypatch):
    from test_runtime import CONFIG

    entered = asyncio.Event()

    async def interrupted(datapoint, value):
        entered.set()
        await asyncio.Event().wait()

    config = lifecycle.DeviceConfig.model_validate(CONFIG)
    await lifecycle.manager.apply(config, persist=False)
    write = AsyncMock(side_effect=interrupted)
    monkeypatch.setattr(fake_knx.instances[0], "write", write)
    command = {
        "command": "write_datapoint", "config_id": "office",
        "target": {"config_id": "office"},
        "args": {"datapoint_id": "light", "value": True},
    }
    attempt = asyncio.create_task(
        lifecycle.automation_registry().dispatch(command, idempotency_key="interrupted")
    )
    await asyncio.wait_for(entered.wait(), timeout=3)
    attempt.cancel()
    with pytest.raises(asyncio.CancelledError):
        await attempt
    await lifecycle.manager.stop_all()
    await lifecycle.manager.apply(config, persist=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test", headers=HEADERS
    ) as client:
        response = await client.post(
            "/command", json=command, headers={"X-PiPhi-Idempotency-Key": "interrupted"}
        )
        assert response.status_code == 409
        assert response.json()["detail"]["retryable"] is False
    write.assert_awaited_once()
    assert not fake_knx.instances[-1].writes


@pytest.mark.anyio
async def test_matching_core_row_rehydrates_then_shuts_down(monkeypatch, fake_knx):
    from test_runtime import CONFIG

    async def get(client, url, **kwargs):
        assert kwargs["headers"]["X-Container-Id"] == "owner"
        return httpx.Response(
            200, request=httpx.Request("GET", url),
            json=[{"container_id": "owner", "config_data": CONFIG}],
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    async with lifecycle.lifespan(create_app()):
        assert lifecycle.registry.ids() == ["office"]
    assert not fake_knx.instances[0].connected
    assert not lifecycle.registry.entries
