import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_bermuda_presence import lifecycle, main, state
from piphi_network_bermuda_presence.coordinator import PresenceCoordinator
from piphi_network_bermuda_presence.gateway import GatewayError
from piphi_network_bermuda_presence.routes import config
from piphi_network_bermuda_presence.schemas import DeviceConfig

HEADERS = {"X-Container-Id": "local", "X-PiPhi-Integration-Token": "core-canary"}
DEVICE = json.loads((Path(__file__).parents[1] / "examples/config.json").read_text())


@pytest.fixture
def provision(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "local")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "core-canary")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "stale")
    monkeypatch.setattr(state.runtime.auth, "container_id", "old")
    monkeypatch.setattr(config, "apply_config", AsyncMock())
    monkeypatch.setattr(config, "apply_config_snapshot", AsyncMock(return_value={}))
    monkeypatch.setattr(lifecycle, "apply_config_snapshot", AsyncMock())
    path = tmp_path / "snapshot.json"
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    return path


@pytest.mark.anyio
@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_first_request_and_restart_require_provisioning(provision, monkeypatch, missing):
    monkeypatch.delenv(missing)
    state.runtime.auth.internal_token = state.runtime.auth.container_id = ""
    snapshot = {"container_id": "local", "configs": [DEVICE]}
    provision.write_text(json.dumps(snapshot))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://app") as client:
        assert (await client.get("/health")).status_code == 200
        for path, data in [("/config", DEVICE), ("/config/sync", snapshot)]:
            assert (await client.post(path, headers=HEADERS, json=data)).status_code == 503
    assert state.runtime.auth.internal_token == state.runtime.auth.container_id == ""
    state.runtime.auth.update(container_id="local", internal_token="core-canary")
    client = AsyncMock()
    await lifecycle.startup_sync(state.runtime, client)
    client.get.assert_not_called()
    lifecycle.apply_config_snapshot.assert_not_called()
    config.apply_config.assert_not_called()
    config.apply_config_snapshot.assert_not_called()


@pytest.mark.anyio
async def test_auth_and_aliases_before_apply(provision):
    mirrored = HEADERS | {"Authorization": "Bearer core-canary"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://app") as client:
        for headers in [
            {"X-PiPhi-Integration-Token": "core-canary"},
            {"X-Container-Id": "local", "Authorization": "Bearer core-canary"},
            HEADERS | {"X-Container-Id": "foreign"},
            HEADERS | {"X-PiPhi-Container-Id": "foreign"},
            [*mirrored.items(), ("Authorization", "Bearer core-canary")],
            HEADERS | {"X-PiPhi-Integration-Token": "stale"},
            HEADERS | {"Authorization": "Bearer gateway-canary"},
            [*HEADERS.items(), ("X-Container-Id", "foreign")],
            [*HEADERS.items(), ("X-PiPhi-Integration-Token", "foreign")],
        ]:
            assert (await client.get("/state", headers=headers)).status_code == 401
        foreign = DEVICE | {"container_id": "local", "containerId": "foreign"}
        snapshot = {"container_id": "local", "configs": [DEVICE]}
        for path, body in [
            ("/config", foreign), ("/config/sync", snapshot | {"configs": [foreign]}),
            ("/config/sync", snapshot | {"containerId": "foreign"}),
            ("/deconfigure", {"config_id": "test", "containerId": "foreign"}),
        ]:
            assert (await client.post(path, json=body, headers=mirrored)).status_code == 401
        config.apply_config.assert_not_called()
        config.apply_config_snapshot.assert_not_called()
        invalid = {"id": "x", "api_token": "secret-canary"}
        for path, body in [("/config", invalid), ("/config/sync", snapshot | {"configs": [invalid]})]:
            response = await client.post(path, json=body, headers=mirrored)
            assert response.status_code == 422
            assert "canary" not in response.text
        assert (await client.post("/config", headers=mirrored, json=DEVICE)).status_code == 200
        assert (await client.post("/config/sync", headers=HEADERS, json=snapshot)).status_code == 200
        diagnostics = await client.get("/diagnostics", headers=HEADERS)
        assert diagnostics.status_code == 200 and "canary" not in diagnostics.text


@pytest.mark.anyio
@pytest.mark.parametrize("extra", [
    {"containerId": "foreign"}, {"configs": [DEVICE | {"containerId": "foreign"}]},
    {"internalToken": "stale"}, {"container_id": None}, {"configs": [DEVICE | {"gateway_url": "http://localhost.bad"}]},
])
async def test_invalid_cache_stops_before_core_and_gateway(provision, extra):
    provision.write_text(json.dumps({"container_id": "local", "configs": [DEVICE]} | extra))
    client = AsyncMock()
    await lifecycle.startup_sync(state.runtime, client)
    client.get.assert_not_called()
    lifecycle.apply_config_snapshot.assert_not_called()


@pytest.mark.anyio
async def test_verified_cache_then_foreign_core_row(provision):
    provision.write_text(json.dumps({"container_id": "local", "internal_token": "core-canary", "configs": [DEVICE]}))
    requests = []

    def core(request):
        requests.append(request)
        return httpx.Response(200, json=[{"config_data": DEVICE | {"containerId": "foreign"}}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        await lifecycle.startup_sync(state.runtime, client)
    assert len(requests) == 1 and all(requests[0].headers[k] == v for k, v in HEADERS.items())
    lifecycle.apply_config_snapshot.assert_awaited_once()
    snapshot = lifecycle.apply_config_snapshot.await_args.args[0]
    assert snapshot.internal_token is None
    assert snapshot.configs[0].container_id == "local"
    assert snapshot.configs[0].api_token.get_secret_value() == DEVICE["api_token"]


@pytest.mark.anyio
async def test_gateway_failure_does_not_echo_secrets(provision, monkeypatch):
    config.apply_config.side_effect = GatewayError("gateway-canary")
    device = DeviceConfig.model_validate(DEVICE | {"internalToken": "core-canary"})
    assert "canary" not in str(state.make_entry(device))
    coordinator = PresenceCoordinator(device, lambda *_: None)
    coordinator.last_error = "gateway-canary"
    monkeypatch.setitem(state.coordinators, device.id, coordinator)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://app") as client:
        response = await client.post("/config", json=DEVICE, headers=HEADERS)
        assert response.status_code == 502 and "canary" not in response.text
        diagnostics = await client.get("/diagnostics", headers=HEADERS)
        assert diagnostics.status_code == 200 and "canary" not in diagnostics.text
