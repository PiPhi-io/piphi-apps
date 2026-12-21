from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    build_config_apply_response,
    build_config_remove_response,
)

from ..schemas import DeviceConfig, DeviceSnapshot
from ..settings import CONTAINER_ID, config_identity, matches_scope, reject_legacy_provider
from ..state import (
    apply_config,
    config_sync,
    registry,
    remove_config,
)

router = APIRouter(tags=["config"])


def checked_config_id(*items: dict) -> str | None:
    if not all(matches_scope(item) for item in items):
        raise HTTPException(403, "invalid runtime scope")
    try:
        return config_identity(*items)
    except ValueError as exc:
        raise HTTPException(403, "invalid config identity") from exc


@router.post("/config")
async def configure(payload: DeviceConfig, request: Request):
    checked_config_id(await request.json())
    await apply_config(payload)
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=CONTAINER_ID,
        metadata={"host": payload.host, "alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: DeviceSnapshot, request: Request):
    body = await request.json()
    if not matches_scope(body):
        raise HTTPException(403, "invalid runtime scope")
    ids = [checked_config_id(item) for item in body.get("configs", [])]
    ids.extend(snapshot.deleted_config_ids)
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "duplicate config identity")
    reject_legacy_provider()
    ack = await config_sync.apply_snapshot(
        snapshot=snapshot,
        active_config_ids=registry.ids(),
        apply_config=apply_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )
    if ack.status == "synced" and snapshot.config_hash is not None:
        ack.metadata["config_hash"] = snapshot.config_hash
    return ack


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    nested = payload.get("config", {})
    config_id = checked_config_id(payload, nested)
    if "config" in payload and not checked_config_id(nested):
        raise HTTPException(403, "missing nested config identity")
    if not config_id:
        return {"ok": False, "reason": "missing config_id"}
    removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str, payload: dict[str, Any] | None = None):
    if payload is not None:
        checked_config_id({"id": config_id}, payload, payload.get("config", {}))
    removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
