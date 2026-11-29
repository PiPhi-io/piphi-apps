from __future__ import annotations

from fastapi import APIRouter

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..settings import PROJECT_KIND
from ..state import registry, starter

router = APIRouter(tags=["health"])


@router.get("/health")
async def health():
    return starter.health_response(metadata={"active_configs": len(registry.ids())})


@router.get("/diagnostics")
async def diagnostics():
    states = {}
    for config_id in registry.ids():
        entry = registry.get(config_id) or {}
        snapshot = registry.state_snapshots.get(config_id, {}).get("state", {})
        states[config_id] = {
            "location_id": entry.get("location_id"),
            "connected": snapshot.get("connected"),
            "data_stale": snapshot.get("data_stale"),
            "stale_reason": snapshot.get("stale_reason"),
            "provider_status": snapshot.get("provider_status"),
            "source_updated_at": snapshot.get("source_updated_at"),
            "hourly_count": len(snapshot.get("hourly_forecast", [])),
            "daily_count": len(snapshot.get("daily_forecast", [])),
            "next_fetch_at": entry.get("next_fetch_at"),
        }
    return starter.diagnostics_response(
        diagnostics={
            "active_config_ids": registry.ids(),
            "recent_event_count": len(registry.recent_events),
            "kind": PROJECT_KIND,
            "locations": states,
            "contract": {
                "endpoints": ENDPOINTS,
                "required": REQUIRED_ENDPOINTS,
            },
        }
    )
