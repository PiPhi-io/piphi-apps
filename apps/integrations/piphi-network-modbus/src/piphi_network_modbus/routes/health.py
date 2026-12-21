from __future__ import annotations

from fastapi import APIRouter

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..settings import INTEGRATION_ID, PROJECT_KIND
from ..state import polling_diagnostics, registry, starter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health():
    return {"status": "ok", "integration": {"id": INTEGRATION_ID}, "runtime": {}}


@router.get("/diagnostics")
async def diagnostics():
    return starter.diagnostics_response(
        diagnostics={
            "active_config_ids": registry.ids(),
            "recent_event_count": len(registry.recent_events),
            "modbus": polling_diagnostics(),
            "kind": PROJECT_KIND,
            "contract": {
                "endpoints": ENDPOINTS,
                "required": REQUIRED_ENDPOINTS,
            },
        }
    )
