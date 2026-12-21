from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..contract import ENTITY_PROFILE
from ..state import capabilities, commands, registry

router = APIRouter(tags=["entities"])


@router.get("/entities")
async def entities() -> dict[str, Any]:
    runtime_entities = []
    for config_id, entry in registry.entries.items():
        state = registry.state_snapshots.get(config_id, {}).get("state", {})
        runtime_entities.append({
            **ENTITY_PROFILE,
            "id": entry["device_id"],
            "name": entry.get("alias") or "Kaiterra Device",
            "config_id": entry["config_id"],
            "device_id": entry["device_id"],
            "manufacturer": "Kaiterra",
            "model": entry.get("model"),
            "metadata": {
                "device_ref": entry.get("device_ref"),
            },
            "capabilities": [
                key for key in capabilities
                if key in state or key in commands or key in entry.get("discovered_metrics", ())
            ],
        })
    return {"entities": runtime_entities, "capabilities": capabilities, "commands": commands}
