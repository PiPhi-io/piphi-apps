from __future__ import annotations

import json
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    RuntimeConfigApplyResponse,
    RuntimeConfigRemoveResponse,
    RuntimeConfigSnapshot,
    RuntimeConfigSyncResponse,
    build_config_apply_response,
    build_config_remove_response,
)
from piphi_runtime_kit_python.fastapi import sync_runtime_auth_from_fastapi_payload
from pydantic import ValidationError

from .. import sensors
from ..state import (
    I2CSensorRuntimeConfig,
    apply_config,
    config_sync,
    registry,
    remove_config,
    runtime,
    typed_snapshot_configs,
)

router = APIRouter(tags=["config"])


def _check_scope(request: Request, *scopes: Any) -> None:
    expected = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    headers = request.headers.getlist("X-Container-Id")
    if len(headers) > 1 or (expected and headers != [expected]):
        raise HTTPException(403, "Invalid runtime container")
    supplied = [*headers, *scopes]
    if any(not isinstance(value, str) or not value.strip() or value != supplied[0] for value in supplied):
        raise HTTPException(403, "Invalid runtime container")


@router.post("/config", response_model=RuntimeConfigApplyResponse)
async def configure(payload: I2CSensorRuntimeConfig, request: Request) -> RuntimeConfigApplyResponse:
    sensors.require_backend()
    sync_runtime_auth_from_fastapi_payload(runtime, request, payload)
    await apply_config(payload)
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"adapter": payload.adapter, "bus": payload.bus, "sensor_model": payload.sensor_model},
    )


@router.get("/config")
async def get_config() -> dict[str, Any]:
    return {"configs": [entry["config"] for entry in registry.entries.values()]}


@router.post("/configs/sync", response_model=RuntimeConfigSyncResponse)
@router.post("/config/sync", response_model=RuntimeConfigSyncResponse)
async def sync_config(snapshot: RuntimeConfigSnapshot, request: Request) -> RuntimeConfigSyncResponse:
    _check_scope(request, snapshot.container_id)
    if snapshot.configs:
        sensors.require_backend()
    runtime.auth.sync_from_headers(request.headers, payload_container_id=snapshot.container_id)
    try:
        typed_configs = typed_snapshot_configs(snapshot)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc
    return await config_sync.apply_snapshot(
        snapshot=snapshot.model_copy(update={"configs": typed_configs}),
        active_config_ids=registry.ids(),
        apply_config=apply_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return fields


@router.post("/deconfigure/{config_id}", response_model=RuntimeConfigRemoveResponse)
async def deconfigure_config(config_id: str, request: Request) -> RuntimeConfigRemoveResponse:
    return await _remove_target(request, config_id)


@router.post("/deconfigure", response_model=RuntimeConfigRemoveResponse)
async def deconfigure(request: Request) -> RuntimeConfigRemoveResponse:
    return await _remove_target(request)


async def _remove_target(request: Request, path_id: str | None = None) -> RuntimeConfigRemoveResponse:
    # Core wraps the saved config, which can contain secrets and retired adapter fields.
    # Only the envelope and its immediate config identify the removal target.
    raw = await request.body()
    try:
        payload = json.loads(raw, object_pairs_hook=_unique_fields) if raw else {}
    except (ValueError, RecursionError) as exc:
        raise HTTPException(400, "Invalid removal envelope") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Invalid removal envelope")
    aliases = ("id", "config_id", "configId")
    sources = [payload]
    if "config" in payload:
        nested = payload["config"]
        if not isinstance(nested, dict) or not any(key in nested for key in aliases):
            raise HTTPException(400, "Invalid removal envelope")
        sources.append(nested)
    scopes = [item[key] for item in sources for key in ("container_id", "containerId") if key in item]
    _check_scope(request, *scopes)
    targets = [item[key] for item in sources for key in aliases if key in item]
    if raw and not targets:
        raise HTTPException(400, "Missing removal target")
    if path_id is not None:
        targets.append(path_id)
    if not targets or any(
        not isinstance(key, str) or not key or not key.isprintable() or key.strip() != key or key != targets[0]
        for key in targets
    ):
        raise HTTPException(status_code=400, detail="An unambiguous config_id is required")
    config_id = targets[0]
    removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
