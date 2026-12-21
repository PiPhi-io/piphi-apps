from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..state import get_entry_or_404, registry, request_refresh

router = APIRouter(tags=["telemetry"])


@router.post("/telemetry/example")
async def telemetry_example():
    entry = registry.primary_entry()
    if entry is None:
        return {"ok": False, "reason": "no configured devices"}
    requested = request_refresh(str(entry["config_id"]))
    if not requested:
        raise HTTPException(503, "printer offline or refresh rate-limited")
    return {"status": "requested"}


@router.post("/telemetry/device/{config_id}/example")
async def telemetry_for_device(config_id: str):
    entry = get_entry_or_404(config_id)
    requested = request_refresh(str(entry["config_id"]))
    if not requested:
        raise HTTPException(503, "printer offline or refresh rate-limited")
    return {"status": "requested"}
