from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..contract import LOCATION_ENTITY
from ..state import capabilities, commands, registry

router = APIRouter(tags=["entities"])


@router.get("/entities")
async def entities() -> dict[str, Any]:
    entries = list(registry.entries.values())
    runtime_entities = [
        {
            "id": entry["device_id"],
            "name": entry.get("alias") or "MET Norway forecast",
            "config_id": entry["config_id"],
            "device_id": entry["device_id"],
            **LOCATION_ENTITY,
        }
        for entry in entries
    ]
    return {"entities": runtime_entities, "capabilities": capabilities, "commands": commands}
