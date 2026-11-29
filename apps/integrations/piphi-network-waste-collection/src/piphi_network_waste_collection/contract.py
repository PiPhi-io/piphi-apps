from __future__ import annotations

from typing import Any

ENDPOINTS = {
    "health": "/health", "diagnostics": "/diagnostics", "discover": "/discover",
    "entities": "/entities", "state": "/state", "config": "/config",
    "config_sync": "/config/sync", "deconfigure": "/deconfigure",
    "ui_config": "/ui-config", "events": "/events", "command": "/command",
}
REQUIRED_ENDPOINTS = ["health", "entities", "command", "config", "ui_config"]

CAPABILITIES: dict[str, dict[str, Any]] = {
    "connected": {"kind": "sensor", "unit": "bool"},
    "source_status": {"kind": "sensor", "value_kind": "text"},
    "schedule_stale": {"kind": "sensor", "unit": "bool"},
    "next_collection_date": {"kind": "sensor", "value_kind": "text"},
    "next_collection_type": {"kind": "sensor", "value_kind": "text"},
    "days_until_collection": {"kind": "sensor", "value_kind": "numeric", "unit": "days"},
    "previous_collection_date": {"kind": "sensor", "value_kind": "text"},
    "previous_collection_type": {"kind": "sensor", "value_kind": "text"},
    "refresh": {"kind": "action"},
}
COMMANDS: dict[str, dict[str, Any]] = {
    "refresh": {"description": "Re-evaluate the user-maintained schedule.", "timeout_ms": 5000}
}

CONFIG_SCHEMA: dict[str, Any] = {
    "schema": {
        "title": "Manual waste collection schedules",
        "description": "Enter schedules you maintain yourself. No municipality or calendar source is contacted.",
        "type": "object",
        "required": ["schedule_timezone", "streams"],
        "properties": {
            "alias": {"type": "string", "title": "Schedule name", "maxLength": 80},
            "schedule_timezone": {"type": "string", "title": "IANA time zone"},
            "streams": {
                "type": "array", "title": "Collection streams", "minItems": 1, "maxItems": 32,
                "items": {
                    "type": "object", "required": ["id", "waste_type"],
                    "properties": {
                        "id": {"type": "string", "title": "Stable stream ID", "pattern": "^[a-z0-9][a-z0-9_-]{0,63}$"},
                        "waste_type": {"type": "string", "title": "Waste type", "maxLength": 60},
                        "recurrence": {
                            "type": ["object", "null"],
                            "properties": {
                                "frequency": {"enum": ["weekly", "monthly"]},
                                "interval": {"type": "integer", "minimum": 1, "maximum": 52},
                                "start_date": {"type": "string", "format": "date"},
                                "end_date": {"type": ["string", "null"], "format": "date"},
                            },
                            "required": ["frequency", "start_date"],
                        },
                        "dates": {"type": "array", "items": {"type": "string", "format": "date"}},
                        "exceptions": {
                            "type": "array", "items": {
                                "type": "object", "required": ["date", "action"],
                                "properties": {
                                    "date": {"type": "string", "format": "date"},
                                    "action": {"enum": ["skip", "reschedule"]},
                                    "replacement_date": {"type": ["string", "null"], "format": "date"},
                                },
                            },
                        },
                    },
                },
            },
        },
    },
    "uiSchema": {
        "schedule_timezone": {"placeholder": "Europe/London"},
        "streams": {"ui:description": "Use stable IDs; renaming a waste type will not change entity identity."},
    },
}

FALLBACK_ENTITY: dict[str, Any] = {
    "id": "schedule-stream", "name": "Manual collection stream", "device_id": "schedule-stream",
    "entity_type": "calendar",
    "capabilities": list(CAPABILITIES),
    "available_commands": [{"id": "refresh", "label": "Re-evaluate schedule", "kind": "action"}],
    "dashboard": {"allowed_widgets": ["tile", "stat", "button"], "default_widget": "tile"},
}
