from __future__ import annotations

from typing import Any

ENDPOINTS = {
    "health": "/health", "diagnostics": "/diagnostics", "discover": "/discover", "entities": "/entities",
    "state": "/state", "config": "/config", "config_sync": "/config/sync", "deconfigure": "/deconfigure",
    "ui_config": "/ui-config", "events": "/events", "command": "/command",
}
REQUIRED_ENDPOINTS = ["health", "entities", "command", "config", "ui_config"]
CAPABILITIES: dict[str, dict[str, Any]] = {
    "connected": {"kind": "sensor", "unit": "bool"},
    "available": {"kind": "sensor", "unit": "bool"},
    "stale": {"kind": "sensor", "unit": "bool"},
    "online": {"kind": "sensor", "unit": "bool"},
    "on_battery": {"kind": "sensor", "unit": "bool"},
    "low_battery": {"kind": "sensor", "unit": "bool"},
    "status_raw": {"kind": "sensor", "unit": "string"},
    "alarms": {"kind": "sensor", "unit": "string"},
    "battery_charge_percent": {"kind": "sensor", "unit": "%"},
    "battery_runtime_seconds": {"kind": "sensor", "unit": "s"},
    "load_percent": {"kind": "sensor", "unit": "%"},
    "input_voltage_v": {"kind": "sensor", "unit": "V"},
    "output_voltage_v": {"kind": "sensor", "unit": "V"},
    "freshness_timestamp": {"kind": "sensor", "unit": "timestamp"},
}
COMMANDS: dict[str, dict[str, Any]] = {}
CONFIG_SCHEMA: dict[str, Any] = {
    "schema": {
        "title": "Network UPS Tools server", "type": "object", "required": ["host", "tls_policy"],
        "properties": {
            "host": {"type": "string", "title": "upsd host"},
            "port": {"type": "integer", "title": "upsd port", "minimum": 1, "maximum": 65535, "default": 3493},
            "alias": {"type": "string", "title": "Display name"},
            "username": {"type": "string", "title": "Read-only username"},
            "password": {"type": "string", "title": "Password"},
            "tls_policy": {"type": "string", "title": "TLS policy", "enum": ["required", "preferred", "disabled"], "default": "required"},
            "custom_ca_path": {"type": "string", "title": "Mounted custom CA path"},
            "poll_interval_seconds": {"type": "integer", "minimum": 5, "maximum": 3600, "default": 30},
            "stale_after_seconds": {"type": "integer", "minimum": 15, "maximum": 86400, "default": 120},
        },
    },
    "uiSchema": {"host": {"placeholder": "upsd.lan"}, "password": {"ui:widget": "password"}, "username": {"ui:widget": "password"}},
}
FALLBACK_ENTITY: dict[str, Any] = {}
