from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..normalization import stable_server_id, stable_ups_id
from ..state import capabilities, commands, registry

router = APIRouter(tags=["entities"])


@router.get("/entities")
async def entities() -> dict[str, Any]:
    entries = list(registry.entries.values())
    runtime_entities = []
    for entry in entries:
        server_id = entry.get("server_id") or stable_server_id(entry["host"], entry["port"])
        for device in entry.get("devices", []):
            ups_name = device["ups_name"]
            runtime_entities.append({
                "id": stable_ups_id(server_id, ups_name), "name": entry.get("alias") or device.get("description") or ups_name,
                "config_id": entry["config_id"], "device_id": stable_ups_id(server_id, ups_name), "parent_device_id": server_id,
                "entity_type": "sensor", "capabilities": list(capabilities), "available_commands": [],
                "dashboard": {"allowed_widgets": ["tile", "stat"], "default_widget": "tile"},
            })
    return {"entities": runtime_entities, "capabilities": capabilities, "commands": commands}
