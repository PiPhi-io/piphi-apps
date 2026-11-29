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
    "available": {"kind": "sensor", "unit": "bool"},
    "stale": {"kind": "sensor", "unit": "bool"},
    "printer_state": {"kind": "sensor"},
    "printer_state_reasons": {"kind": "sensor"},
    "markers": {"kind": "sensor"},
    "pages_completed": {"kind": "sensor", "unit": "pages"},
    "impressions_completed": {"kind": "sensor", "unit": "impressions"},
    "media_sheets_completed": {"kind": "sensor", "unit": "sheets"},
    "monochrome_impressions_completed": {"kind": "sensor", "unit": "impressions"},
    "color_impressions_completed": {"kind": "sensor", "unit": "impressions"},
    "last_success_at": {"kind": "sensor"},
    "last_attempt_at": {"kind": "sensor"},
    "freshness_seconds": {"kind": "sensor", "unit": "s"},
    "refresh": {"kind": "action"},
}

COMMANDS: dict[str, dict[str, Any]] = {
    "refresh": {"description": "Read current printer attributes now.", "timeout_ms": 30000}
}

CONFIG_SCHEMA: dict[str, Any] = {
    "schema": {
        "title": "IPP printer setup",
        "type": "object",
        "required": [
            "uri"
        ],
        "properties": {
            "uri": {
                "type": "string",
                "title": "Printer URI",
                "pattern": "^ipps?://"
            },
            "alias": {
                "type": "string",
                "title": "Alias"
            },
            "username": {"type": "string", "title": "Username"},
            "password": {"type": "string", "title": "Password", "format": "password"},
            "ca_cert_path": {"type": "string", "title": "Mounted custom CA path"},
            "poll_interval_seconds": {
                "type": "integer",
                "title": "Poll Interval Seconds",
                "minimum": 30,
                "maximum": 3600,
                "default": 60
            },
            "request_timeout_seconds": {
                "type": "integer",
                "title": "Request Timeout Seconds",
                "minimum": 3,
                "maximum": 30,
                "default": 8
            },
            "stale_after_seconds": {
                "type": "integer",
                "title": "Mark Stale After Seconds",
                "minimum": 60,
                "maximum": 86400,
                "default": 180
            }
        }
    },
    "uiSchema": {
        "uri": {
            "placeholder": "ipps://printer.local:631/ipp/print"
        },
        "alias": {
            "placeholder": "Office Device"
        },
        "poll_interval_seconds": {
            "placeholder": "60"
        },
        "request_timeout_seconds": {
            "placeholder": "8"
        },
        "stale_after_seconds": {
            "placeholder": "180"
        }
    }
}

FALLBACK_ENTITY: dict[str, Any] = {
    "id": "ipp-printer",
    "name": "IPP printer",
    "device_id": "ipp-printer",
    "entity_type": "sensor",
    "capabilities": [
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
            "table"
        ],
        "default_widget": "tile"
    }
}
