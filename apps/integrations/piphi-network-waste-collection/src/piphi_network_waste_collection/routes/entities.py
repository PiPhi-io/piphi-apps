from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..contract import FALLBACK_ENTITY
from ..native import pull_only
from ..state import capabilities, commands, registry, stream_device_id

router = APIRouter(tags=["entities"])


@router.get("/entities")
async def entities() -> dict[str, Any]:
    entries = list(registry.entries.values())
    native = pull_only()
    runtime_entities = []
    for entry in entries:
        for stream in entry["config"]["streams"]:
            device_id = stream_device_id(entry, stream["id"])
            runtime_entities.append(
                {
                    "id": device_id,
                    "name": stream["waste_type"],
                    "config_id": entry["config_id"],
                    "device_id": device_id,
                    "stream_id": stream["id"],
                    "entity_type": FALLBACK_ENTITY["entity_type"],
                    "capabilities": [
                        key for key in FALLBACK_ENTITY["capabilities"]
                        if not native or capabilities[key].get("kind") != "action"
                    ],
                    "available_commands": [] if native else FALLBACK_ENTITY["available_commands"],
                    "dashboard": (
                        {"allowed_widgets": ["tile", "stat"], "default_widget": "tile"}
                        if native else FALLBACK_ENTITY["dashboard"]
                    ),
                }
            )
    return {
        "entities": runtime_entities,
        "capabilities": {
            key: value for key, value in capabilities.items()
            if not native or value.get("kind") != "action"
        },
        "commands": {} if native else commands,
    }
