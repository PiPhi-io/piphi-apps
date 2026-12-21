from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from piphi_runtime_kit_python import build_event_list_response

from ..security import redact
from ..state import registry

router = APIRouter(tags=["events"])


@router.get("/events")
async def events():
    return build_event_list_response(redact(registry.recent_events))


@router.post("/events/example", status_code=410)
async def event_example() -> JSONResponse:
    return JSONResponse(status_code=410, content={"ok": False, "reason": "Example events are disabled"})


@router.post("/events/device/{config_id}/example", status_code=410)
async def device_event_example(config_id: str) -> JSONResponse:
    return await event_example()
