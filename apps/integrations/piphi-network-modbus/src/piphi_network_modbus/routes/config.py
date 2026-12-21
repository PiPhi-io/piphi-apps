from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    build_config_apply_response,
    build_config_remove_response,
)

from ..schemas import DeviceConfig
from ..runtime_auth import ScopedSnapshot
from ..security import safe_error_code
from ..state import (
    apply_config,
    reconcile_snapshot,
    registry,
    remove_config,
)

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: DeviceConfig, request: Request):
    payload = payload.model_copy(update={"container_id": request.state.container_id})
    try:
        await apply_config(payload)
    except (ConnectionError, OSError, RuntimeError, TimeoutError, ValueError) as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "error": "configuration_probe_failed",
                "reason": safe_error_code(exc),
            },
        ) from exc
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"host": payload.host, "alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: ScopedSnapshot):
    return await reconcile_snapshot(snapshot.bind_configs())


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    if "config_id" not in payload and "configId" not in payload:
        return {"ok": False, "reason": "missing config_id"}
    return await _remove_matching(payload.get("config_id", payload.get("configId")), payload)


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str, request: Request):
    # Runtime authentication already checked raw JSON and duplicate keys.
    payload = await request.json() if await request.body() else {}
    return await _remove_matching(config_id, payload)


async def _remove_matching(config_id: object, payload: object):
    if not isinstance(config_id, str) or not config_id or config_id != config_id.strip():
        raise HTTPException(422, "Invalid configuration identity")
    # Only the request and Core's config envelope carry target aliases.
    # Point, composite and other nested provider IDs are independent.
    if not isinstance(payload, dict) or not isinstance(payload.get("config", {}), dict):
        raise HTTPException(422, "Invalid configuration envelope")
    for envelope in (payload, payload.get("config", {})):
        for key in ("id", "config_id", "configId"):
            if key in envelope and envelope[key] != config_id:
                raise HTTPException(422, "Conflicting configuration identity")
    removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
