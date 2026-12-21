from __future__ import annotations

from fastapi.testclient import TestClient

from piphi_network_llm_vision.contract import COMMANDS, REQUIRED_ENDPOINTS
from piphi_network_llm_vision.main import app


def test_runtime_implements_contract_routes() -> None:
    routes = set(app.openapi()["paths"])
    for path in [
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
        "/events/device/{config_id}/example",
        "/telemetry/example",
        "/telemetry/device/{config_id}/example",
        "/command",
    ]:
        assert path in routes

    assert REQUIRED_ENDPOINTS == ["health", "config", "ui_config"]
    assert COMMANDS == {}


def test_quarantine_explicitly_declines_reviewed_jobs_without_authentication() -> None:
    with TestClient(app) as client:
        contract = client.get("/contract").json()
        assert contract["installable"] is False
        assert contract["ready"] is False
        assert contract["reviewed_analysis"] is None
        for version in ("v1", "v2"):
            assert client.post(f"/{version}/vision/jobs", json={}).status_code == 404
