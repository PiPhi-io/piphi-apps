from __future__ import annotations

from piphi_network_knx.contract import COMMANDS, CONFIG_SCHEMA, REQUIRED_ENDPOINTS
from piphi_network_knx.main import app


def test_runtime_implements_contract_routes() -> None:
    routes = set(app.openapi()["paths"])
    for path in [
        "/health",
        "/ready",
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
    assert set(COMMANDS) == {"read_datapoint", "write_datapoint"}


def test_setup_schema_matches_the_editable_runtime_surface() -> None:
    properties = set(CONFIG_SCHEMA["schema"]["properties"])
    assert {
        "host",
        "port",
        "alias",
        "transport",
        "local_ip",
        "rate_limit",
        "queue_size",
        "connect_timeout_seconds",
        "command_timeout_seconds",
        "reconnect_backoff_seconds",
        "allow_writes",
        "datapoints",
    } <= properties
