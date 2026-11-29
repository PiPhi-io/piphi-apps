from __future__ import annotations

from fastapi import APIRouter
from piphi_runtime_kit_python import build_event_list_response

from ..security import redact
from ..state import registry

router = APIRouter(tags=["events"])


@router.get("/events")
async def events():
    return build_event_list_response(redact(registry.recent_events))
