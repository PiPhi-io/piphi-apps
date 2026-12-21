from __future__ import annotations

from piphi_network_dyson.contract import COMMANDS, REQUIRED_ENDPOINTS
from piphi_network_dyson.main import app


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
    assert not COMMANDS
    assert not any(path.endswith("/example") or path.startswith("/telemetry") for path in routes)
