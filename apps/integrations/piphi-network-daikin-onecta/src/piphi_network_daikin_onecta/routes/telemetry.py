from fastapi import APIRouter

from ..state import get_entry_or_404, refresh_entry, registry

router = APIRouter(tags=["telemetry"])


async def _queue_current_state(entry):
    state = await refresh_entry(entry)
    return {
        "status": "queued",
        "config_id": entry["config_id"],
        "climate_count": state.get("climate_count", 0),
    }


@router.post("/telemetry/example")
async def telemetry_example():
    entry = registry.primary_entry()
    if entry is None:
        return {"ok": False, "reason": "no configured accounts"}
    return await _queue_current_state(entry)


@router.post("/telemetry/device/{config_id}/example")
async def telemetry_for_device(config_id: str):
    return await _queue_current_state(get_entry_or_404(config_id))
