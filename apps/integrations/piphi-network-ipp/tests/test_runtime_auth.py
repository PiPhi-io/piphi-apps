import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from piphi_network_ipp import lifecycle, state
from piphi_network_ipp.main import app
from piphi_network_ipp.routes import config, discovery

TOKEN = "X-PiPhi-Integration-Token"
OWNER = "X-Container-Id"
HEADERS = [(TOKEN, "runtime-token"), (OWNER, "ipp-container")]


@pytest.fixture
async def api(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "ipp-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "core-id")
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    monkeypatch.setattr(config, "apply_config", AsyncMock())
    monkeypatch.setattr(discovery, "discover_printers", AsyncMock(return_value=[]))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_missing_identity_never_restores_polls_or_discovers(api, monkeypatch, missing):
    monkeypatch.delenv(missing)
    monkeypatch.setattr(lifecycle, "restore_persisted_state", Mock())
    monkeypatch.setattr(lifecycle, "poll_printers", AsyncMock())
    async with asyncio.timeout(2), lifecycle.lifespan(app):
        assert (await api.get("/health")).status_code == 200
        for path in ["/state", "/diagnostics", "/events", "/entities", "/contract", "/ui-config"]:
            assert (await api.get(path, headers=HEADERS)).status_code == 503
        for path in ["/command", "/config", "/config/sync", "/deconfigure/p", "/discover"]:
            assert (await api.post(path, headers=HEADERS, json={})).status_code == 503
    lifecycle.restore_persisted_state.assert_not_called()
    lifecycle.poll_printers.assert_not_called()
    discovery.discover_printers.assert_not_awaited()


@pytest.mark.parametrize("headers", [
    HEADERS[:1], HEADERS + [("x-container-id", "ipp-container")],
    HEADERS + [(TOKEN, "other")], HEADERS + [(TOKEN, "runtime-token")],
    HEADERS + [("Authorization", "Bearer other")], HEADERS + [("X-PiPhi-Container-Id", "other")],
])
async def test_ambiguous_headers_block_discovery(api, headers):
    assert (await api.post("/discover", headers=headers, json={})).status_code == 401
    discovery.discover_printers.assert_not_awaited()


@pytest.mark.parametrize("path,raw", [
    ("/config/sync", '{"container_id":"other","container_id":"ipp-container","configs":[]}'),
    ("/config/sync", '{"container_id":"ipp-container","configs":[{"id":"p","containerId":"other"}]}'),
    ("/command", '{"target":{"args":{"integrationId":"other"}}}'),
    ("/discover", '{"inputs":{"internalToken":"other"}}'),
    ("/deconfigure/p?containerId=other", '{}'),
])
async def test_nested_scope_precedes_validation_and_effects(api, path, raw):
    result = await api.post(path, headers=[*HEADERS, ("Content-Type", "application/json")], content=raw)
    assert result.status_code == 401
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token
    config.apply_config.assert_not_awaited()
    discovery.discover_printers.assert_not_awaited()


async def test_authenticated_config_uses_provisioning_not_shared_auth_mutation(api):
    data = {"id": "p", "uri": "ipps://printer.local/ipp/print"}
    assert (await api.post("/config", headers=HEADERS, json=data)).status_code == 200
    assert config.apply_config.await_args.args[0].container_id == "ipp-container"
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token


async def test_sync_inherits_scope_after_alias_validation(api, monkeypatch):
    apply = AsyncMock(return_value={"ok": True})
    monkeypatch.setattr(config, "config_sync", Mock(apply_snapshot=apply))
    data = {"id": "p", "uri": "ipps://printer.local/ipp/print"}
    body = {"containerId": "ipp-container", "configs": [data]}
    assert (await api.post("/config/sync", headers=HEADERS, json=body)).status_code == 200
    item = apply.await_args.kwargs["snapshot"].configs[0]
    assert (item.container_id, item.integration_id) == ("ipp-container", "core-id")
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token


async def test_restore_accepts_only_owned_credentials(api, monkeypatch):
    rows = {
        key: {"config": {"id": key, "uri": "ipps://printer.local/ipp/print",
                         "container_id": owner, "integration_id": "core-id"}, "uuid": key}
        for key, owner in [("good", "ipp-container"), ("foreign", "other"), ("unknown", None)]
    }
    rows["nested"] = {"config": {**rows["good"]["config"], "id": "nested",
                                 "extra": [{"containerId": "foreign"}]}, "uuid": "nested"}
    monkeypatch.setattr(state, "_store", lambda: Mock(load=lambda: {"entries": rows}))
    assert state.restore_persisted_state() == 1
    assert state.registry.ids() == ["good"]
