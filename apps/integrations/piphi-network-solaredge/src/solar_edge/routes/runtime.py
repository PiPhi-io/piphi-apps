from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..settings import (
    INTEGRATION_ID,
    INTEGRATION_NAME,
    INTEGRATION_VERSION,
    PROJECT_DOMAIN,
    PROJECT_KIND,
    PROJECT_PRESET,
)
from ..solaredge_client import power_is_current
from ..state import registry, solaredge_service, starter

router = APIRouter(tags=["runtime"])


@router.get("/state")
async def state(
    refresh: bool = False,
    refresh_request_id: str | None = None,
) -> dict[str, Any]:
    try:
        payload = await starter.state.response(
            refresh=refresh,
            refresh_request_id=refresh_request_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Age the response, not the original observation or its last_updated timestamp.
    now = solaredge_service.clock.now()
    for entry in payload["entries"].values():
        latest = entry.get("latest_state")
        if latest is not None and not power_is_current(latest.get("source_observed_at"), now):
            entry["latest_state"] = {**latest, "stale": True, "available": False}
    payload["summary"] = {
        "active_config_count": len(registry.ids()),
        "recent_event_count": len(registry.recent_events),
    }
    return payload


@router.get("/contract")
async def contract() -> dict[str, Any]:
    return {
        "integration_id": INTEGRATION_ID,
        "name": INTEGRATION_NAME,
        "version": INTEGRATION_VERSION,
        "kind": PROJECT_KIND,
        "preset": PROJECT_PRESET,
        "domain": PROJECT_DOMAIN,
        "endpoints": ENDPOINTS,
        "required": REQUIRED_ENDPOINTS,
    }
