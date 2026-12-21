from secrets import compare_digest

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    RuntimeConfig,
    RuntimeConfigSnapshot,
    build_config_remove_response,
    extract_runtime_auth_headers,
)

from ..contract import UNSUPPORTED
from ..state import apply_config, config_sync, registry, remove_config, runtime

router = APIRouter(tags=["config"])


def authorize_removal(request: Request, scope: str | None = None) -> None:
    # Never bootstrap authority from a rejected setup or a cleanup request.
    expected_scope, token = runtime.auth.resolve()
    headers = extract_runtime_auth_headers(request.headers)
    if (
        not expected_scope
        or not token
        or headers.container_id != expected_scope
        or not compare_digest(token.encode(), headers.internal_token.encode())
        or (scope is not None and scope != expected_scope)
    ):
        raise HTTPException(status_code=401, detail="Invalid runtime authentication")


@router.post("/config")
async def configure(payload: RuntimeConfig):
    await apply_config(payload)


@router.post("/config/sync")
async def sync_config(snapshot: RuntimeConfigSnapshot, request: Request):
    # The Kit removes missing entries before applying new ones. Reject mixed
    # snapshots up front and never interpret an omitted list as "remove all".
    if snapshot.configs:
        raise HTTPException(status_code=501, detail=UNSUPPORTED)
    authorize_removal(request, snapshot.container_id)
    if "configs" not in snapshot.model_fields_set or not snapshot.container_id.strip():
        raise HTTPException(status_code=400, detail="Explicit empty snapshot required")
    return await config_sync.apply_snapshot(
        snapshot=snapshot,
        active_config_ids=registry.ids(),
        apply_config=apply_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


@router.post("/deconfigure")
async def deconfigure(payload: dict, request: Request):
    authorize_removal(request)
    return await remove_target(payload)


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str, request: Request, payload: dict | None = None):
    authorize_removal(request)
    return await remove_target(payload or {}, config_id)


async def remove_target(payload: dict, config_id: str | None = None):
    nested = payload.get("config", {})
    if not isinstance(nested, dict):
        raise HTTPException(status_code=400, detail="Invalid config envelope")
    for source in (payload, nested):
        for key in ("id", "config_id", "configId"):
            if key not in source:
                continue
            value = source[key]
            if not isinstance(value, str) or not value.strip() or config_id not in (None, value):
                raise HTTPException(status_code=400, detail="A single config_id is required")
            config_id = value
    if not config_id or not config_id.strip():
        raise HTTPException(status_code=400, detail="Missing config_id")
    return build_config_remove_response(
        config_id=config_id,
        removed=await remove_config(config_id),
        metadata={"remaining_configs": registry.ids()},
    )
