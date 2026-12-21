import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from piphi_network_bambu_lab import lifecycle, state
from piphi_network_bambu_lab.main import app
from piphi_network_bambu_lab.routes import commands, config, telemetry

TOKEN = "X-PiPhi-Integration-Token"
OWNER = "X-Container-Id"
HEADERS = [(TOKEN, "test-token"), (OWNER, "bambu")]


@pytest.fixture
async def api(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "bambu")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "core-id")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    monkeypatch.setattr(config, "apply_config", AsyncMock())
    monkeypatch.setattr(commands, "dispatch_automation_action_from_fastapi", AsyncMock())
    monkeypatch.setattr(telemetry, "request_refresh", Mock(return_value=True))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_no_bypass_or_unprovisioned_boot(api, monkeypatch, missing):
    monkeypatch.delenv(missing)
    monkeypatch.setattr(lifecycle, "startup_sync", AsyncMock())
    async with asyncio.timeout(2), lifecycle.lifespan(app):
        assert (await api.get("/health")).status_code == 200
        for path in ["/state", "/diagnostics", "/events", "/entities", "/contract", "/ui-config"]:
            assert (await api.get(path, headers=HEADERS)).status_code == 503
        for path in ["/command", "/config", "/config/sync", "/deconfigure/p", "/telemetry/example"]:
            assert (await api.post(path, headers=HEADERS, json={})).status_code == 503
    lifecycle.startup_sync.assert_not_awaited()


@pytest.mark.parametrize("headers", [
    HEADERS[:1], HEADERS + [("x-container-id", "bambu")],
    HEADERS + [(TOKEN, "other")], HEADERS + [(TOKEN, "test-token")],
    HEADERS + [("Authorization", "Bearer other")], HEADERS + [("X-PiPhi-Container-Id", "other")],
])
async def test_ambiguous_headers_cannot_request_status(api, headers):
    state.registry.set("p", {"config_id": "p", "container_id": "bambu"})
    assert (await api.post("/telemetry/example", headers=headers)).status_code == 401
    telemetry.request_refresh.assert_not_called()


@pytest.mark.parametrize("path,raw", [
    ("/config/sync", '{"container_id":"other","container_id":"bambu","configs":[]}'),
    ("/config/sync", '{"container_id":"bambu","configs":[{"id":"p","containerId":"other"}]}'),
    ("/command", '{"target":{"args":{"integrationId":"other"}}}'),
    ("/telemetry/example", '{"args":{"internalToken":"other"}}'),
    ("/deconfigure/p?containerId=other", '{}'),
])
async def test_raw_scope_rejected_before_mutation(api, path, raw):
    result = await api.post(path, headers=[*HEADERS, ("Content-Type", "application/json")], content=raw)
    assert result.status_code == 401
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token
    commands.dispatch_automation_action_from_fastapi.assert_not_awaited()
    config.apply_config.assert_not_awaited()


async def test_scoped_config_and_telemetry_never_teach_shared_auth(api):
    data = {"id": "p", "host": "192.168.1.10", "serial": "ABC123456", "model": "P1S",
            "access_code": "fixture-value", "developer_mode_acknowledged": True}
    assert (await api.post("/config", headers=HEADERS, json=data)).status_code == 200
    assert config.apply_config.await_args.args[0].container_id == "bambu"
    state.registry.set("p", {"config_id": "p", "container_id": "bambu"})
    assert (await api.post("/telemetry/example", headers=HEADERS)).status_code == 200
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token


async def test_sync_inherits_scope_after_alias_validation(api, monkeypatch):
    apply = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(config, "config_sync", Mock(apply_snapshot=apply))
    data = {"id": "p", "host": "192.168.1.10", "serial": "ABC123456", "model": "P1S",
            "access_code": "fixture-value", "developer_mode_acknowledged": True}
    body = {"containerId": "bambu", "configs": [data]}
    assert (await api.post("/config/sync", headers=HEADERS, json=body)).status_code == 200
    item = apply.await_args.kwargs["snapshot"].configs[0]
    assert (item.container_id, item.integration_id) == ("bambu", "core-id")
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token


@pytest.mark.parametrize("status", [200, 409])
async def test_core_pull_rejects_duplicate_raw_owner_or_hold(api, monkeypatch, status):
    monkeypatch.setattr(state.runtime.auth, "container_id", "bambu")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "test-token")
    apply = AsyncMock()
    monkeypatch.setattr(lifecycle, "config_sync", Mock(apply_snapshot=apply))
    raw = b'''[{"container_id":"other","container_id":"bambu","integration_id":"core-id",
        "active":true,"config_id":"p","config_data":{"host":"192.168.1.10","serial":"ABC123456",
        "model":"P1S","access_code":"fixture-value","developer_mode_acknowledged":true}}]'''
    if status == 409:
        raw = raw.replace(b'"container_id":"other",', b'')
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, content=raw)
    )) as client:
        await lifecycle.startup_sync(state.runtime, client)
    apply.assert_not_awaited()
