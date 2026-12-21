from __future__ import annotations

from fastapi import APIRouter
from piphi_runtime_kit_python import schedule_telemetry_delivery

from ..state import get_entry_or_404, refresh_entry, registry, runtime, telemetry

router = APIRouter(tags=["telemetry"])


@router.post("/telemetry/example")
async def telemetry_example():
    entry = registry.primary_entry()
    if entry is None:
        return {"ok": False, "reason": "no configured devices"}
    if not entry.get("latest_metrics"):
        await refresh_entry(entry)
    schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=runtime.auth,
        config_id=str(entry["config_id"]),
        device_id=str(entry["device_id"]),
        container_id=entry.get("container_id"),
        metrics=entry.get("latest_metrics") or {"connected": False},
        units=entry.get("latest_units") or {},
    )
    return {"status": "queued"}


@router.post("/telemetry/device/{config_id}/example")
async def telemetry_for_device(config_id: str):
    entry = get_entry_or_404(config_id)
    if not entry.get("latest_metrics"):
        await refresh_entry(entry)
    schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=runtime.auth,
        config_id=str(entry["config_id"]),
        device_id=str(entry["device_id"]),
        container_id=entry.get("container_id"),
        metrics=entry.get("latest_metrics") or {"connected": False},
        units=entry.get("latest_units") or {},
    )
    return {"status": "queued"}
