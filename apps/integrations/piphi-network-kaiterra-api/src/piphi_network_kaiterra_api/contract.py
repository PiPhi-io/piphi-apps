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
    "connected": {
        "kind": "sensor",
        "unit": "bool"
    },
    "available": {"kind": "sensor", "unit": "bool"},
    "stale": {"kind": "sensor", "unit": "bool"},
    "temperature_c": {
        "kind": "sensor",
        "unit": "C"
    },
    "refresh": {
        "kind": "action"
    },
    "api_rate_limit_remaining": {
        "kind": "sensor",
        "unit": "requests"
    },
    "api_latency_ms": {
        "kind": "sensor",
        "unit": "ms"
    },
    "co2_ppm": {
        "kind": "sensor",
        "unit": "ppm"
    },
    "humidity_percent": {
        "kind": "sensor",
        "unit": "%"
    },
    "pm1_ug_m3": {
        "kind": "sensor",
        "unit": "ug/m3"
    },
    "pm25_ug_m3": {
        "kind": "sensor",
        "unit": "ug/m3"
    },
    "pm10_ug_m3": {
        "kind": "sensor",
        "unit": "ug/m3"
    },
    "tvoc_ppb": {
        "kind": "sensor",
        "unit": "ppb"
    },
    "ozone_ppb": {
        "kind": "sensor",
        "unit": "ppb"
    },
    "pressure_pa": {"kind": "sensor", "unit": "Pa"},
    "illuminance_lux": {"kind": "sensor", "unit": "lx"},
    "color_temperature_k": {"kind": "sensor", "unit": "K"},
    "co_ppm": {"kind": "sensor", "unit": "ppm"},
    "no2_ppb": {"kind": "sensor", "unit": "ppb"},
    "sync_cloud": {
        "kind": "action"
    }
}

COMMANDS: dict[str, dict[str, Any]] = {
    "refresh": {
        "description": "Refresh the device state.",
        "args_schema": {},
        "timeout_ms": 5000
    },
    "sync_cloud": {
        "description": "Synchronize state from the vendor cloud.",
        "args_schema": {},
        "timeout_ms": 15000
    }
}

CONFIG_SCHEMA: dict[str, Any] = {
    "schema": {
        "title": "Piphi Network Kaiterra Api Setup",
        "type": "object",
        "required": [
            "device_udid",
            "api_key"
        ],
        "properties": {
            "device_udid": {
                "type": "string",
                "title": "Kaiterra Device UDID",
                "writeOnly": True
            },
            "alias": {
                "type": "string",
                "title": "Alias"
            },
            "api_key": {
                "type": "string",
                "title": "API Key",
                "writeOnly": True
            },
            "poll_interval_seconds": {
                "type": "integer",
                "title": "Poll Interval Seconds",
                "minimum": 60,
                "maximum": 86400,
                "default": 300
            }
        }
    },
    "uiSchema": {
        "alias": {
            "placeholder": "Office Kaiterra"
        },
        "api_key": {
            "placeholder": "Kaiterra API key",
            "ui:widget": "password"
        },
        "device_udid": {
            "placeholder": "Kaiterra device UUID",
            "ui:widget": "password",
            "help": "The official API requires an explicit device UDID and does not provide account-wide device listing. PiPhi never selects a first device."
        },
        "poll_interval_seconds": {
            "placeholder": "60"
        }
    }
}

ENTITY_PROFILE: dict[str, Any] = {
    "entity_type": "sensor",
    "available_commands": [
        {
            "id": "refresh",
            "label": "Refresh",
            "args_schema": COMMANDS["refresh"]["args_schema"],
            "kind": "action"
        },
        {
            "id": "sync_cloud",
            "label": "Sync Cloud",
            "args_schema": COMMANDS["sync_cloud"]["args_schema"],
            "kind": "action"
        }
    ],
    "dashboard": {
        "allowed_widgets": [
            "tile",
            "stat",
            "button"
        ],
        "default_widget": "tile"
    }
}
