from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    RuntimeConfig,
    RuntimeConfigSnapshot,
    build_config_apply_response,
    build_config_remove_response,
    validate_typed_configs,
)
from pydantic import AliasChoices, Field

from ..schemas import DeviceConfig, check_legacy_selection
from ..state import (
    apply_config,
    config_sync,
    preflight_config,
    registry,
    remove_config,
)

router = APIRouter(tags=["config"])


class ScopedSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))


async def _apply_typed_config(config: RuntimeConfig) -> None:
    await apply_config(DeviceConfig.model_validate(config.model_dump()))


@router.post("/config")
async def configure(payload: DeviceConfig, request: Request):
    payload = payload.model_copy(update=request.state.runtime_scope)
    preflight_config(payload)
    await apply_config(payload)
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"host": payload.host, "alias": payload.alias, "simulation_mode": False},
    )


@router.post("/config/sync")
async def sync_config(snapshot: ScopedSnapshot, request: Request):
    try:
        check_legacy_selection(snapshot.model_extra)
        typed_configs = [
            config.model_copy(update=request.state.runtime_scope)
            for config in validate_typed_configs(snapshot.configs, DeviceConfig)
        ]
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid printer configuration") from exc
    seen_ids: set[str] = set()
    seen_serials: set[str | None] = set()
    for config in typed_configs:
        preflight_config(config)
        key = config.config_id or config.id
        if key in seen_ids or config.serial in seen_serials:
            raise HTTPException(status_code=409, detail="Duplicate printer target")
        seen_ids.add(key)
        seen_serials.add(config.serial)
    return await config_sync.apply_snapshot(
        snapshot=snapshot.model_copy(update={**request.state.runtime_scope, "configs": typed_configs}),
        active_config_ids=registry.ids(),
        apply_config=_apply_typed_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    config_id = payload.get("config_id") or payload.get("configId")
    if not config_id:
        return {"ok": False, "reason": "missing config_id"}
    removed = await remove_config(str(config_id))
    return build_config_remove_response(
        config_id=str(config_id),
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str):
    removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
