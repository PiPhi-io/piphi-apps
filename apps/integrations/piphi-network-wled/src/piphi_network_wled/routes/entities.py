from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from ..state import capabilities, commands, entities_for_entry, registry

router = APIRouter(tags=["entities"])


@router.get("/entities")
async def entities() -> dict[str, Any]:
    result = [entity for entry in registry.entries.values() for entity in entities_for_entry(entry)]
    return {"entities": result, "capabilities": capabilities, "commands": commands}
