from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..state import get_entry_or_404, refresh_config, registry

router = APIRouter(tags=["telemetry"])


@router.post("/telemetry/example")
async def telemetry_example():
    entry = registry.primary_entry()
    if entry is None:
        return {"ok": False, "reason": "no configured devices"}
    try:
        await refresh_config(str(entry["config_id"]))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="BLE gateway unavailable") from exc
    return {"status": "queued"}


@router.post("/telemetry/device/{config_id}/example")
async def telemetry_for_device(config_id: str):
    get_entry_or_404(config_id)
    try:
        await refresh_config(config_id)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="BLE gateway unavailable") from exc
    return {"status": "queued"}
