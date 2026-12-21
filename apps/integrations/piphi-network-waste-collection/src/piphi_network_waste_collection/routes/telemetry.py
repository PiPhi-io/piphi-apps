from fastapi import APIRouter

router = APIRouter(tags=["telemetry"])


@router.post("/telemetry/example", status_code=410, deprecated=True)
async def telemetry_example():
    return {"ok": False, "reason": "Telemetry examples have been retired"}


@router.post("/telemetry/device/{config_id}/example", status_code=410, deprecated=True)
async def telemetry_for_device(config_id: str):
    return await telemetry_example()
