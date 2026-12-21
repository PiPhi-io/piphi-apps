from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from piphi_runtime_kit_python import RuntimeStateService

from ..contract import ENDPOINTS, REQUIRED_ENDPOINTS
from ..settings import (
    INTEGRATION_ID,
    INTEGRATION_NAME,
    INTEGRATION_VERSION,
    PROJECT_DOMAIN,
    PROJECT_KIND,
    PROJECT_PRESET,
)
from ..state import refresh_for_state, registry, resolve_target, starter

router = APIRouter(tags=["runtime"])


@router.get("/state")
async def state(
    refresh: bool = False,
    refresh_request_id: str | None = None,
    device_id: str | None = None,
    config_id: str | None = None,
    entity_id: str | None = None,
) -> dict[str, Any]:
    entry = resolve_target({"device_id": device_id, "config_id": config_id, "entity_id": entity_id})
    service = starter.state
    if entry is not None:
        async def read_device() -> None:
            await refresh_for_state(entry)

        service = RuntimeStateService(registry)
        service.provide(read_device, source=INTEGRATION_ID)
    try:
        payload = await service.response(
            refresh=refresh,
            refresh_request_id=refresh_request_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if entry is not None:
        key = entry["config_id"]
        entries = payload["entries"]
        payload["entries"] = {key: entries[key]} if key in entries else {}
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
