from __future__ import annotations

from fastapi import APIRouter

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..security import redact
from ..settings import PROJECT_KIND
from ..state import registry, starter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health():
    return starter.health_response(metadata={"active_configs": len(registry.ids())})


@router.get("/diagnostics")
async def diagnostics():
    entries = {
        config_id: {
            "device_id": entry.get("device_id"),
            "transport": entry.get("uri_scheme"),
            "manufacturer": entry.get("manufacturer"),
            "model": entry.get("model"),
            "state": registry.state_snapshots.get(config_id),
        }
        for config_id, entry in registry.entries.items()
    }
    response = starter.diagnostics_response(
        diagnostics={
            "active_config_ids": registry.ids(),
            "recent_event_count": len(registry.recent_events),
            "kind": PROJECT_KIND,
            "contract": {
                "endpoints": ENDPOINTS,
                "required": REQUIRED_ENDPOINTS,
            },
            "entries": entries,
        }
    )
    return redact(response.model_dump(mode="json"))
