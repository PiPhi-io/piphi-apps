from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    RuntimeConfigSnapshot,
    build_config_apply_response,
    build_config_remove_response,
    validate_typed_configs,
)
from pydantic import ValidationError

from ..schemas import DeviceConfig
from ..state import (
    apply_config,
    apply_config_snapshot,
    registry,
    remove_config,
)

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: DeviceConfig, request: Request) -> Any:
    payload = payload.model_copy(update={"container_id": request.state.owner})
    try:
        await apply_config(payload)
    except ConnectionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: RuntimeConfigSnapshot) -> Any:
    try:
        typed_configs = validate_typed_configs(snapshot.configs, DeviceConfig)
        return await apply_config_snapshot(snapshot.model_copy(update={"configs": typed_configs}))
    except ValidationError:
        raise HTTPException(status_code=422, detail="Invalid configuration") from None
    except ConnectionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from None


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]) -> Any:
    return await _deconfigure(payload)


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str, payload: dict[str, Any] | None = None) -> Any:
    return await _deconfigure(payload or {}, path_id=config_id)


async def _deconfigure(body: dict[str, Any], *, path_id: str | None = None) -> Any:
    nested = body.get("config", {})
    if not isinstance(nested, dict):
        raise HTTPException(422, "Invalid configuration")
    ids = [
        scope[key]
        for scope in (body, nested)
        for key in ("config_id", "configId", "id")
        if key in scope
    ]
    if path_id is not None:
        ids.append(path_id)
    if not ids or any(
        not isinstance(value, str) or not value.strip() or value != ids[0] for value in ids
    ):
        raise HTTPException(422, "Missing or conflicting configuration ID")
    config_id = ids[0].strip()
    removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
