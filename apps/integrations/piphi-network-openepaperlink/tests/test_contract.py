from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from piphi_network_openepaperlink import state
from piphi_network_openepaperlink.ap import AccessPointSnapshot
from piphi_network_openepaperlink.contract import COMMANDS, REQUIRED_ENDPOINTS
from piphi_network_openepaperlink.main import app


@pytest.mark.anyio
async def test_config_identity_matches_served_schema_and_core_key(monkeypatch):
    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text())
    config = manifest["config"]
    assert config["identity_fields"] == manifest["identity"]["fields"] == ["config_id"]
    assert "config_id" in config["runtime_fields"]
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "fixture")

    async def fetch(host):
        return AccessPointSnapshot(())

    monkeypatch.setattr(state, "snapshot_fetcher", fetch)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime",
        headers={"X-PiPhi-Integration-Token": "fixture", "X-Container-Id": "oepl-container"},
    ) as client:
        served = (await client.get(config["endpoint"])).raise_for_status().json()
        assert served["identity_fields"] == config["identity_fields"]
        assert set(served["schema"]["properties"]) == set(config["editable_fields"])
        assert "config_id" not in served["schema"]["properties"]
        response = await client.post(
            "/config", json={"host": "192.168.1.2", "id": "legacy", "config_id": "core-key"}
        )
        response.raise_for_status()
        assert state.registry.ids() == ["core-key"]


def test_runtime_implements_only_the_supported_contract_routes() -> None:
    routes = set(app.openapi()["paths"])
    assert routes == {
        "/health",
        "/diagnostics",
        "/discover",
        "/config",
        "/config/sync",
        "/deconfigure",
        "/deconfigure/{config_id}",
        "/ui-config",
        "/entities",
        "/state",
        "/contract",
        "/events",
        "/command",
    }
    assert REQUIRED_ENDPOINTS == ["health", "entities", "command", "config", "ui_config"]
    assert set(COMMANDS) == {"refresh"}
    assert not any("example" in route or "telemetry" in route for route in routes)
