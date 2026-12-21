from fastapi import APIRouter

router = APIRouter(tags=["telemetry"])


@router.post("/telemetry/example", status_code=410)
@router.post("/telemetry/device/{config_id}/example", status_code=410)
async def telemetry_example(config_id: str | None = None):
    return {"ok": False, "reason": "Example telemetry is disabled"}
