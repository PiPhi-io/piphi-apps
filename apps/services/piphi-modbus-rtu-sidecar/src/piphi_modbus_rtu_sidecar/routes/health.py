from __future__ import annotations

from fastapi import APIRouter

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..settings import INTEGRATION_ID, PROJECT_KIND
from ..state import controllers, registry, starter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health():
    return {"status": "ok", "integration": {"id": INTEGRATION_ID}, "runtime": {}}


@router.get("/diagnostics")
async def diagnostics():
    responsive = sum(1 for controller in controllers.values() if controller.state()["connected"])
    return starter.diagnostics_response(
        diagnostics={
            "ready": bool(controllers) and responsive == len(controllers),
            "active_bus_count": len(controllers),
            "responsive_bus_count": responsive,
            "active_config_ids": registry.ids(),
            "recent_event_count": len(registry.recent_events),
            "kind": PROJECT_KIND,
            "contract": {
                "endpoints": ENDPOINTS,
                "required": REQUIRED_ENDPOINTS,
            },
        }
    )
