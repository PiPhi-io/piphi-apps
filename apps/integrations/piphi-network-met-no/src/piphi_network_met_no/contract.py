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
    "data_stale": {"kind": "sensor", "unit": "bool"},
    "temperature_c": {"kind": "sensor", "unit": "°C"},
    "pressure_hpa": {"kind": "sensor", "unit": "hPa"},
    "humidity_percent": {"kind": "sensor", "unit": "%"},
    "wind_speed_m_s": {"kind": "sensor", "unit": "m/s"},
    "wind_direction_deg": {"kind": "sensor", "unit": "°"},
    "wind_gust_m_s": {"kind": "sensor", "unit": "m/s"},
    "cloud_cover_percent": {"kind": "sensor", "unit": "%"},
    "dew_point_c": {"kind": "sensor", "unit": "°C"},
    "uv_index": {"kind": "sensor", "unit": "1"},
    "condition": {"kind": "sensor", "unit": "code"},
    "hourly_forecast": {"kind": "state", "unit": "forecast[]"},
    "daily_forecast": {"kind": "state", "unit": "forecast[]"},
    "refresh": {"kind": "action"}
}

COMMANDS: dict[str, dict[str, Any]] = {
    "refresh": {"description": "Refresh when the provider cache deadline permits.", "timeout_ms": 30000}
}

CONFIG_SCHEMA: dict[str, Any] = {
    "schema": {
        "title": "MET Norway Locationforecast",
        "type": "object",
        "required": [
            "latitude", "longitude", "elevation_m"
        ],
        "properties": {
            "latitude": {"type": "number", "title": "Latitude", "minimum": -90, "maximum": 90},
            "longitude": {"type": "number", "title": "Longitude", "minimum": -180, "maximum": 180},
            "elevation_m": {"type": "integer", "title": "Ground elevation (m)", "minimum": -500, "maximum": 9000},
            "timezone": {"type": "string", "title": "IANA timezone", "default": "UTC"},
            "alias": {
                "type": "string",
                "title": "Alias"
            },
            "poll_interval_seconds": {
                "type": "integer",
                "title": "Poll Interval Seconds",
                "minimum": 10800,
                "maximum": 86400,
                "default": 10800
            }
        }
    },
    "uiSchema": {
        "latitude": {"placeholder": "59.9139"},
        "longitude": {"placeholder": "10.7522"},
        "elevation_m": {"placeholder": "23"},
        "timezone": {"placeholder": "Europe/Oslo"},
        "alias": {
            "placeholder": "Office Device"
        },
        "poll_interval_seconds": {
            "placeholder": "10800"
        }
    }
}

FALLBACK_ENTITY: dict[str, Any] = {
    "id": "met-no-location",
    "name": "MET Norway forecast",
    "device_id": "met-no-location",
    "entity_type": "sensor",
    "capabilities": [
        "connected",
        *CAPABILITIES.keys()
    ],
    "available_commands": [
        {
            "id": "refresh",
            "label": "Refresh",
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
