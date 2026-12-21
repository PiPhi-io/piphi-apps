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
from ..state import cached_state, registry, starter

router = APIRouter(tags=["runtime"])


@router.get("/state")
async def state(refresh: bool = False, refresh_request_id: str | None = None) -> dict[str, Any]:
    try:
        payload = await starter.state.response(
            refresh=refresh, refresh_request_id=refresh_request_id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    for key, item in payload["entries"].items():
        if "latest_state" in item:
            item["latest_state"] = cached_state(key, item["latest_state"])
    if payload.get("refresh", {}).get("performed"):
        samples = [
            item.get("latest_state", {}).get("last_sample_at")
            for item in payload["entries"].values()
        ]
        if (
            not samples
            or not all(samples)
            or any(item["latest_state"]["stale"] for item in payload["entries"].values())
        ):
            payload["refresh"].update(performed=False, status="failed")
            payload["refresh"].pop("observed_at", None)
        else:
            payload["refresh"]["observed_at"] = min(samples)
    payload["summary"] = {
        "active_config_count": len(registry.ids()),
        "active_cycle_count": sum(
            1
            for item in registry.state_snapshots.values()
            if item.get("state", {}).get("cycle_active")
        ),
        "recent_event_count": len(registry.recent_events),
    }
    return payload


@router.get("/contract")
async def contract():
    return {
        "integration_id": INTEGRATION_ID,
        "name": INTEGRATION_NAME,
        "version": INTEGRATION_VERSION,
        "kind": PROJECT_KIND,
        "preset": PROJECT_PRESET,
        "domain": PROJECT_DOMAIN,
        "endpoints": ENDPOINTS,
        "required": REQUIRED_ENDPOINTS,
        "monitoring_only": True,
    }
