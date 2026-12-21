from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..gateway import gateway
from ..runtime_auth import provisioned_pair
from ..settings import PROJECT_KIND
from ..state import registry, starter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health():
    try:
        provisioned_pair()
    except HTTPException:
        return starter.health_response(metadata={"ready": False, "service_available": False})
    detail = await gateway.diagnostics()
    ready = gateway.service_available and (not gateway.consumers or gateway.receiver_healthy)
    return starter.health_response(metadata={"ready": ready, "active_configs": len(registry.ids()), **detail})


@router.get("/diagnostics")
async def diagnostics():
    ble = await gateway.diagnostics()
    return starter.diagnostics_response(
        diagnostics={
            "active_config_ids": registry.ids(),
            "recent_event_count": len(registry.recent_events),
            "kind": PROJECT_KIND,
            "ble": ble,
            "contract": {
                "endpoints": ENDPOINTS,
                "required": REQUIRED_ENDPOINTS,
            },
        }
    )
