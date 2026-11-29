from __future__ import annotations

from typing import Any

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

CAPABILITIES: dict[str, dict[str, Any]] = {
    "connected": {"kind": "sensor", "unit": "bool"},
    "available": {"kind": "sensor", "unit": "bool"},
    "on": {"kind": "sensor", "unit": "bool"},
    "input_state": {"kind": "sensor", "unit": "bool"},
    "power_w": {"kind": "sensor", "unit": "W"},
    "voltage_v": {"kind": "sensor", "unit": "V"},
    "current_a": {"kind": "sensor", "unit": "A"},
    "energy_wh": {"kind": "sensor", "unit": "Wh"},
    "temperature_c": {"kind": "sensor", "unit": "°C"},
    "refresh": {"kind": "action"},
    "set_switch": {"kind": "action"},
}
COMMANDS: dict[str, dict[str, Any]] = {
    "refresh": {
        "description": "Read an immediate HTTP snapshot from the configured Shelly device.",
        "timeout_ms": 10000,
    },
    "set_switch": {
        "description": "Set one explicitly allowlisted switch channel and read back its state.",
        "timeout_ms": 15000,
    },
}

CONFIG_SCHEMA: dict[str, Any] = {
    "schema": {
        "title": "Shelly Gen2+ setup",
        "type": "object",
        "required": ["host"],
        "properties": {
            "host": {"type": "string", "title": "Local hostname or IP"},
            "port": {"type": "integer", "title": "Port", "minimum": 1, "maximum": 65535, "default": 80},
            "scheme": {"type": "string", "enum": ["http", "https"], "default": "http"},
            "alias": {"type": "string", "title": "Name"},
            "password": {"type": "string", "title": "Device password", "format": "password"},
            "custom_ca_path": {"type": "string", "title": "Mounted custom CA path"},
            "allowed_switches": {
                "type": "array",
                "title": "Writable switch channels",
                "items": {"type": "integer", "minimum": 0, "maximum": 31},
                "default": [],
            },
            "reconcile_interval_seconds": {"type": "integer", "minimum": 15, "maximum": 3600, "default": 60},
            "stale_after_seconds": {"type": "integer", "minimum": 30, "maximum": 7200, "default": 180},
        },
    },
    "uiSchema": {
        "host": {"placeholder": "shelly-device.local"},
        "password": {"ui:widget": "password"},
        "custom_ca_path": {"placeholder": "/app/certs/home-ca.pem"},
    },
}

FALLBACK_ENTITY: dict[str, Any] = {
    "id": "shelly-unconfigured",
    "name": "Shelly",
    "device_id": "shelly-unconfigured",
    "entity_type": "sensor",
    "capabilities": ["connected", "available", "refresh"],
    "available_commands": [{"id": "refresh", "label": "Refresh", "kind": "action"}],
    "dashboard": {"allowed_widgets": ["tile", "stat"], "default_widget": "tile"},
}
