ENDPOINTS = {
    "health": "/health",
    "diagnostics": "/diagnostics",
    "discover": "/discover",
    "entities": "/entities",
    "state": "/state",
    "config": "/config",
    "config_sync": "/config/sync",
    "deconfigure": "/deconfigure",
    "ui_config": "/ui-config",
    "events": "/events",
    "command": "/command",
}

REQUIRED_ENDPOINTS = ["health", "entities", "command", "config", "ui_config"]
CAPABILITIES = {}
COMMANDS = {}
READINESS = {"device_ready": False, "reason": "dyson_transport_unavailable"}
UNSUPPORTED = {
    "ok": False,
    "error": READINESS["reason"],
    "message": "Dyson device transport is not implemented. Setup and commands are unavailable.",
}
CONFIG_SCHEMA = {
    "schema": {
        "title": "Dyson setup unavailable",
        "description": UNSUPPORTED["message"],
        "type": "object",
        "properties": {},
        "not": {},
    },
    "uiSchema": {"ui:disabled": True},
    **READINESS,
}
