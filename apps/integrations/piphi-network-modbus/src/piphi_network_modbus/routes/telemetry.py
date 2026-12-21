from __future__ import annotations

from fastapi import APIRouter

from ..state import get_entry_or_404, refresh_entry, registry

router = APIRouter(tags=["telemetry"])


@router.post("/telemetry/example")
async def telemetry_example():
    entry = registry.primary_entry()
    if entry is None:
        return {"ok": False, "reason": "no configured devices"}
    state = await refresh_entry(entry)
    return {"status": "queued" if state.get("connected") else "unavailable"}


@router.post("/telemetry/device/{config_id}/example")
async def telemetry_for_device(config_id: str):
    entry = get_entry_or_404(config_id)
    state = await refresh_entry(entry)
    return {"status": "queued" if state.get("connected") else "unavailable"}
