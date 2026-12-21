from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from .. import persistence
from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..settings import PROJECT_KIND
from ..state import diagnostics_for, registry, starter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> Any:
    return starter.health_response(metadata={"active_configs": len(registry.ids())})


@router.get("/diagnostics")
async def diagnostics() -> Any:
    return starter.diagnostics_response(
        diagnostics={
            "storage_ready": persistence.storage_ready,
            "active_config_ids": registry.ids(),
            "recent_event_count": len(registry.recent_events),
            "devices": [diagnostics_for(entry) for entry in registry.entries.values()],
            "kind": PROJECT_KIND,
            "contract": {
                "endpoints": ENDPOINTS,
                "required": REQUIRED_ENDPOINTS,
            },
        }
    )
