from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..native import NATIVE_ROUTES, pull_only
from ..settings import (
    INTEGRATION_ID,
    INTEGRATION_NAME,
    INTEGRATION_VERSION,
    PROJECT_DOMAIN,
    PROJECT_KIND,
    PROJECT_PRESET,
)
from ..state import registry, starter

router = APIRouter(tags=["runtime"])


@router.get("/state")
async def state(
    refresh: bool = False,
    refresh_request_id: str | None = None,
) -> dict[str, Any]:
    try:
        payload = await starter.state.response(
            refresh=True if pull_only() else refresh,
            refresh_request_id=(refresh_request_id or f"native-local:{uuid4()}")
            if pull_only() else refresh_request_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    payload["summary"] = {
        "active_config_count": len(registry.ids()),
        "recent_event_count": len(registry.recent_events),
    }
    return payload


@router.get("/contract")
async def contract() -> dict[str, Any]:
    if pull_only():
        return {
            "integration_id": INTEGRATION_ID,
            "name": INTEGRATION_NAME,
            "version": INTEGRATION_VERSION,
            "kind": PROJECT_KIND,
            "domain": PROJECT_DOMAIN,
            "mode": "native-pull-only",
            "source_status": "manual",
            "configuration_restore": "explicit_reapply",
            "outbound_telemetry": False,
            "routes": [{"method": method, "path": path} for method, path in sorted(NATIVE_ROUTES)],
        }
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
