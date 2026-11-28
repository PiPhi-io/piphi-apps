from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..contract import FALLBACK_ENTITY
from ..state import capabilities, commands, registry

router = APIRouter(tags=["entities"])


@router.get("/entities")
async def entities() -> dict[str, Any]:
    entries = list(registry.entries.values())
    runtime_entities = [
        {
            "id": entry["device_id"],
            "name": entry.get("alias") or f"SolarEdge site {entry.get('site_id')}",
            "config_id": entry["config_id"],
            "device_id": entry["device_id"],
            "entity_type": FALLBACK_ENTITY["entity_type"],
            "capabilities": FALLBACK_ENTITY["capabilities"],
            "available_commands": FALLBACK_ENTITY["available_commands"],
            "dashboard": FALLBACK_ENTITY["dashboard"],
        }
        for entry in entries
    ]
    for entry in entries:
        runtime_entities.extend({
            "id": device["device_id"],
            "name": f"{entry.get('alias') or 'SolarEdge site'} {device['device_type']}",
            "config_id": entry["config_id"],
            "device_id": device["device_id"],
            "parent_device_id": entry["device_id"],
            "entity_type": device["device_type"],
            "model": device.get("model"),
            "capabilities": [],
            "available_commands": [],
        } for device in entry.get("devices", []))
    runtime_entities = runtime_entities or [FALLBACK_ENTITY]
    return {"entities": runtime_entities, "capabilities": capabilities, "commands": commands}
