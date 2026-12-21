from __future__ import annotations

from solar_edge.contract import COMMANDS, REQUIRED_ENDPOINTS
from solar_edge.main import app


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
        "/command",
    ]:
        assert path in routes

    assert REQUIRED_ENDPOINTS == ["health", "entities", "command", "config", "ui_config"]
    assert "refresh" in COMMANDS


def test_production_routes_cannot_publish_fixture_power_or_events():
    routes = set(app.openapi()["paths"])
    assert not any(path.endswith("/example") for path in routes)
