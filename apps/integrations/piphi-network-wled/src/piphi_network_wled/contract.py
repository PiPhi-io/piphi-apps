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
    "stale": {"kind": "sensor", "unit": "bool"},
    "power": {"kind": "sensor", "unit": "bool"},
    "brightness": {"kind": "sensor", "unit": "0-255"},
    "rgb_color": {"kind": "sensor", "unit": "rgb"},
    "white_channel": {"kind": "sensor", "unit": "0-255"},
    "color_temperature": {"kind": "sensor", "unit": "wled-cct"},
    "effect": {"kind": "sensor", "unit": "name"},
    "palette": {"kind": "sensor", "unit": "name"},
    "effect_speed": {"kind": "sensor", "unit": "0-255"},
    "effect_intensity": {"kind": "sensor", "unit": "0-255"},
    "preset": {"kind": "sensor", "unit": "name"},
    "refresh": {"kind": "action"},
    "set_power": {"kind": "action"},
    "set_brightness": {"kind": "action"},
    "set_color": {"kind": "action"},
    "set_effect": {"kind": "action"},
    "set_palette": {"kind": "action"},
    "set_effect_speed": {"kind": "action"},
    "set_effect_intensity": {"kind": "action"},
    "activate_preset": {"kind": "action"},
}

BYTE = {"type": "integer", "minimum": 0, "maximum": 255, "required": True}
CATALOG_ITEM = {"type": "integer", "required": True}


def color_args(capabilities: list[str]) -> dict[str, Any]:
    schema: dict[str, Any] = {}
    cct = "color_temperature" in capabilities
    rgb = "rgb_color" in capabilities
    if rgb or "white_channel" in capabilities:
        schema = {name: {**BYTE, "required": not cct} for name in ("red", "green", "blue")}
    if "white_channel" in capabilities:
        schema["white"] = {**BYTE, "required": not rgb and not cct}
    if cct:
        schema["cct"] = {**BYTE, "required": not schema}
    return schema


COMMANDS: dict[str, dict[str, Any]] = {
    "refresh": {"description": "Refresh WLED state.", "timeout_ms": 12000, "args_schema": {}},
    "set_power": {
        "description": "Set master or segment power.",
        "timeout_ms": 12000,
        "args_schema": {"on": {"type": "boolean", "required": True}},
    },
    "set_brightness": {
        "description": "Set brightness from 0 to 255.",
        "timeout_ms": 12000,
        "args_schema": {"brightness": BYTE},
    },
    "set_color": {
        "description": "Set red, green and blue with optional white, or cct alone.",
        "timeout_ms": 12000,
        "args_schema": color_args(list(CAPABILITIES)),
    },
    "set_effect": {
        "description": "Select a device-advertised effect.",
        "timeout_ms": 12000,
        "args_schema": {"effect": CATALOG_ITEM},
    },
    "set_palette": {
        "description": "Select a device-advertised palette.",
        "timeout_ms": 12000,
        "args_schema": {"palette": CATALOG_ITEM},
    },
    "set_effect_speed": {
        "description": "Set effect speed from 0 to 255.",
        "timeout_ms": 12000,
        "args_schema": {"speed": BYTE},
    },
    "set_effect_intensity": {
        "description": "Set effect intensity from 0 to 255.",
        "timeout_ms": 12000,
        "args_schema": {"intensity": BYTE},
    },
    "activate_preset": {
        "description": "Activate an existing WLED preset.",
        "timeout_ms": 12000,
        "args_schema": {"preset": CATALOG_ITEM},
    },
}

CONFIG_SCHEMA: dict[str, Any] = {
    "schema": {
        "title": "WLED Setup",
        "type": "object",
        "required": ["host"],
        "additionalProperties": False,
        "properties": {
            "host": {"type": "string", "title": "Local WLED host"},
            "alias": {"type": "string", "title": "Name"},
            "poll_interval_seconds": {"type": "integer", "minimum": 15, "maximum": 900, "default": 30},
            "reconciliation_interval_seconds": {
                "type": "integer",
                "minimum": 30,
                "maximum": 900,
                "default": 120,
            },
        },
    },
    "uiSchema": {"host": {"placeholder": "wled.local or 192.168.1.50"}},
}
