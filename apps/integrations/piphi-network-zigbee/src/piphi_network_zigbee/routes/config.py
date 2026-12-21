from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    RuntimeConfigSnapshot,
    build_config_apply_response,
    build_config_remove_response,
    validate_typed_configs,
)
from piphi_runtime_kit_python.fastapi import sync_runtime_auth_from_fastapi_payload
from pydantic import ValidationError

from ..mqtt_runtime import valid_device_topic
from ..schemas import DeviceConfig
from ..state import (
    apply_config,
    check_active_ids,
    config_sync,
    pending_forgets,
    registry,
    remove_config,
    runtime,
)
from ..zigbee_devices import normalize_ieee_address, valid_device_name

router = APIRouter(tags=["config"])


def _snapshot_configs_as_payloads(snapshot: RuntimeConfigSnapshot) -> list[dict[str, Any]]:
    return [
        config.model_dump() if hasattr(config, "model_dump") else dict(config)
        for config in snapshot.configs
    ]


def _normalize_synced_config_identity(config: DeviceConfig) -> DeviceConfig:
    entry_id = str(config.config_id or config.id).strip()
    if not entry_id or config.id == entry_id:
        return config
    return config.model_copy(update={"id": entry_id})


@router.post("/config")
async def configure(payload: DeviceConfig, request: Request):
    if not valid_device_name(payload.friendly_name) or not valid_device_topic({
        "mqtt_base_topic": payload.mqtt_base_topic,
        "mqtt_topic": payload.mqtt_topic or f"{payload.mqtt_base_topic}/{payload.friendly_name}",
    }):
        raise HTTPException(status_code=422, detail="Unsupported Zigbee device topic")
    check_active_ids({str(payload.config_id or payload.id).strip()}, set())
    sync_runtime_auth_from_fastapi_payload(runtime, request, payload)
    await apply_config(payload)
    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=payload.container_id,
        metadata={
            "friendly_name": payload.friendly_name,
            "ieee_address": payload.ieee_address,
            "alias": payload.alias,
        },
    )


@router.post("/config/sync")
async def sync_config(snapshot: RuntimeConfigSnapshot, request: Request):
    if os.getenv("PIPHI_RUNTIME_MODE") == "managed":
        expected = os.getenv("PIPHI_CONTAINER_ID")
        if (
            not expected or request.headers.get("X-Container-Id") != expected
            or snapshot.container_id != expected
            or any(config.container_id not in (None, expected) for config in snapshot.configs)
        ):
            raise HTTPException(status_code=401, detail="invalid runtime container scope")
    try:
        typed_configs = [
            _normalize_synced_config_identity(config)
            for config in validate_typed_configs(_snapshot_configs_as_payloads(snapshot), DeviceConfig)
        ]
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False)
        raise HTTPException(status_code=422, detail=errors) from exc
    deleted = {item.strip() for item in snapshot.deleted_config_ids if item.strip()}
    if not config_sync.is_stale(snapshot):
        check_active_ids({config.id.strip() for config in typed_configs}, deleted)
        # The kit diffs active IDs only. Also finish interrupted forgets after restart.
        for config_id in deleted.difference(registry.ids()):
            await remove_config(config_id, forget=True)

    async def remove_from_snapshot(config_id: str) -> bool:
        return await remove_config(config_id, forget=config_id in deleted)

    runtime.auth.sync_from_headers(request.headers, payload_container_id=snapshot.container_id)
    return await config_sync.apply_snapshot(
        snapshot=snapshot.model_copy(update={"configs": typed_configs}),
        active_config_ids=registry.ids(),
        apply_config=apply_config,
        remove_config=remove_from_snapshot,
        get_active_config_ids=registry.ids,
    )


@router.post("/deconfigure")
async def deconfigure(payload: dict[str, Any]):
    nested = payload.get("config", {})
    if not isinstance(nested, dict):
        raise HTTPException(422, "Invalid config")
    ids = {
        value.strip() for source in (payload, nested) for key in ("config_id", "configId")
        if isinstance(value := source.get(key), str) and value.strip()
    }
    if len(ids) != 1:
        raise HTTPException(422, "Expected one unambiguous config_id")
    config_id = ids.pop()
    entry = registry.get(config_id)
    for source in (payload, nested):
        if entry and "ieee_address" in source:
            try:
                address = normalize_ieee_address(source["ieee_address"])
            except ValueError as exc:
                raise HTTPException(422, "Invalid IEEE address") from exc
            if address != entry["device_id"]:
                raise HTTPException(409, "Zigbee identity mismatch")
    return await deconfigure_by_path(config_id)


@router.post("/deconfigure/{config_id}")
async def deconfigure_by_path(config_id: str):
    config_id = config_id.strip()
    if not config_id:
        raise HTTPException(422, "Missing config_id")
    known = registry.get(config_id) is not None or config_id in pending_forgets
    removed = known and await remove_config(config_id, forget=True)
    return build_config_remove_response(
        config_id=config_id,
        removed=removed,
        metadata={"remaining_configs": registry.ids(), "network_leave_requested": False},
    )
