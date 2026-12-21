from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException
from piphi_runtime_kit_python import (
    RuntimeConfigSnapshot,
    build_config_apply_response,
    build_config_remove_response,
)
from pydantic import BeforeValidator

from ..auth import canonical_config, identity, scoped_snapshot
from ..schemas import DeviceConfig
from ..state import (
    apply_config,
    config_sync,
    registry,
    remove_config,
    retain_cached_state,
)

router = APIRouter(tags=["config"])


@router.post("/config")
async def configure(payload: Annotated[DeviceConfig, BeforeValidator(canonical_config)]) -> Any:
    payload = payload.model_copy(update={"container_id": identity()[0] or None})
    await apply_config(payload)
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={"host": payload.host, "alias": payload.alias},
    )


@router.post("/config/sync")
async def sync_config(snapshot: Annotated[RuntimeConfigSnapshot, BeforeValidator(canonical_config)]) -> Any:
    checked = scoped_snapshot(snapshot)
    if checked is None:
        raise HTTPException(status_code=403, detail="invalid snapshot scope")
    result = await config_sync.apply_snapshot(
        snapshot=checked,
        active_config_ids=registry.ids(),
        apply_config=apply_config,  # type: ignore[arg-type]
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )
    if result.status == "synced":
        await retain_cached_state({item.id: item.model_dump() for item in checked.configs})
    return result


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]) -> Any:
    if "config" in payload:
        nested = payload["config"]
        if not isinstance(nested, dict) or "id" in payload:
            raise HTTPException(status_code=400, detail="invalid deconfigure scope")
        outer_id = payload.get("config_id", payload.get("configId"))
        if outer_id is not None and outer_id != nested.get("config_id", nested.get("configId")):
            raise HTTPException(status_code=400, detail="invalid deconfigure scope")
        payload = nested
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
async def deconfigure_by_path(config_id: str) -> Any:
    removed = await remove_config(config_id)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
