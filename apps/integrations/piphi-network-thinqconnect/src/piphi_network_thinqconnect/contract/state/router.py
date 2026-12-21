from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from piphi_runtime_kit_python import RuntimeStateService

from piphi_network_thinqconnect.contract.config import routes
from piphi_network_thinqconnect.contract.config.routes import (
    resolve_entry_id,
    trigger_refresh,
)
from piphi_network_thinqconnect.lib.observation import current_state
from piphi_network_thinqconnect.lib.runtime_auth import authorize_runtime_request
from piphi_network_thinqconnect.lib.store import (
    get_primary_device,
    registry,
)

router = APIRouter(tags=["state"])
state_service = RuntimeStateService(registry)


SOURCE = "LG ThinQ Connect API"
REPLAY_LIMIT = 64
RefreshScope = tuple[tuple[str, str], ...]


async def _refresh_one(entry_id: str, generation: str, request_id: str) -> dict[str, Any]:
    # gather schedules workers separately. Check the captured binding in the
    # worker, before trigger_refresh can resolve credentials for a reused ID.
    configured = registry.get(entry_id)
    if configured is None or configured.get("refresh_generation") != generation:
        raise HTTPException(status_code=409, detail="ThinQ configuration changed during refresh")
    identity = {
        "config_id": str(configured.get("config_id") or entry_id),
        "device_id": str(configured.get("device_id") or entry_id),
    }
    receipt = {"request_id": request_id, "source": SOURCE, "performed": False}
    try:
        async with asyncio.timeout(10):
            snapshot = await trigger_refresh(entry_id)
    except Exception as exc:
        # Keep provider details private and let every sibling finish independently.
        code = 504 if isinstance(exc, TimeoutError) else 502
        return {
            **identity, "available": False,
            "status_code": exc.status_code if isinstance(exc, HTTPException) else code,
            "refresh": {**receipt, "status": "failed"},
        }

    state = deepcopy(current_state(snapshot["state"], routes.wall_time()))
    if state.get("observation_status") == "observed" and state.get("observed_at"):
        receipt.update(performed=True, status="refreshed", observed_at=state["observed_at"])
    else:
        receipt.update(status="unconfirmed", reason=state.get("observation_status"))
    return {**identity, "latest_state": state, "last_updated": snapshot["last_updated"], "refresh": receipt}


async def _refresh_all_devices(scope: RefreshScope, request_id: str) -> dict[str, Any]:
    results = await asyncio.gather(*(_refresh_one(key, generation, request_id) for key, generation in scope))
    entries = {item["config_id"]: item for item in results if "latest_state" in item}
    failures = {item["config_id"]: item for item in results if "status_code" in item}
    times = [item["refresh"]["observed_at"] for item in results if item["refresh"]["performed"]]
    receipt = {"request_id": request_id, "source": SOURCE, "performed": False}
    if times and len(times) == len(results):
        # The oldest confirmed sample bounds the freshness of the whole batch.
        receipt.update(performed=True, status="refreshed", observed_at=min(times))
    elif times or (entries and failures):
        receipt.update(status="partial")
    else:
        receipt.update(status="failed" if failures else "unconfirmed")
    return {"entries": entries, "failures": failures, "refresh": receipt, "state_scope": "identity-addressed"}


def _refresh_scope() -> RefreshScope:
    return tuple((key, registry.get(key)["refresh_generation"]) for key in registry.ids())


async def _request_refresh(request: Request, container: str, request_id: str) -> dict[str, Any]:
    if not request_id:
        raise HTTPException(status_code=400, detail="refresh_request_id is required when refresh=true")
    scope = _refresh_scope()
    key = (container, request_id)
    # Share in-flight work as well as completed results. A config replacement
    # must never replay a previous account's state under a reused config ID.
    if getattr(request.app.state, "refresh_scope", None) != scope:
        request.app.state.refresh_scope = scope
        request.app.state.refreshes = {}
    refreshes = request.app.state.refreshes
    if key not in refreshes:
        if len(refreshes) >= REPLAY_LIMIT:
            oldest = next((k for k, task in refreshes.items() if task.done()), None)
            if oldest is None:
                raise HTTPException(status_code=503, detail="Too many pending refreshes")
            del refreshes[oldest]
        refreshes[key] = asyncio.create_task(_refresh_all_devices(scope, request_id))
    result = await asyncio.shield(refreshes[key])
    if scope != _refresh_scope():
        raise HTTPException(status_code=409, detail="ThinQ configuration changed during refresh")
    # Receipts describe the original read. Age only the response view, never
    # the shared task result or the live registry.
    now = routes.wall_time()
    entries = {
        key: {**entry, "latest_state": current_state(entry["latest_state"], now)}
        for key, entry in result["entries"].items()
    }
    return {**result, "entries": entries}


def _identity_addressed_entry(entry_id: str) -> tuple[str, dict[str, Any]] | None:
    snapshot = registry.state_snapshots.get(entry_id)
    configured = registry.get(entry_id)
    if not isinstance(snapshot, dict) or not isinstance(configured, dict):
        return None
    state = snapshot.get("state")
    if not isinstance(state, dict):
        return None
    state = current_state(state, routes.wall_time())
    metrics = state.get("metrics")
    latest_state = dict(metrics) if isinstance(metrics, dict) else {}
    latest_state.update(
        {
            key: value
            for key, value in state.items()
            if key != "metrics" and isinstance(value, (str, int, float, bool, type(None)))
        }
    )
    config_id = str(configured.get("config_id") or entry_id)
    device_id = str(configured.get("device_id") or snapshot.get("device_id") or entry_id)
    latest_state["device_id"] = device_id
    return config_id, {
        "config_id": config_id,
        "device_id": device_id,
        "latest_state": latest_state,
        "last_updated": snapshot.get("last_updated"),
    }


@router.get("/state")
async def get_state(
    request: Request,
    device_id: str | None = Query(default=None),
    refresh: bool = Query(default=False),
    refresh_request_id: str | None = Query(default=None),
) -> dict:
    container = authorize_runtime_request(request)
    if refresh_request_id is not None:
        if refresh:
            return await _request_refresh(request, container, refresh_request_id.strip())
        response = await state_service.response()
        now = routes.wall_time()
        for entry in response["entries"].values():
            if "latest_state" in entry:
                entry["latest_state"] = current_state(entry["latest_state"], now)
        return response
    if device_id is None:
        primary_device = get_primary_device()
        if primary_device is None:
            raise HTTPException(status_code=404, detail="No configured device found")

        if len(registry.ids()) > 1:
            failures: dict[str, dict[str, Any]] = {}
            if refresh:
                for configured_id in registry.ids():
                    try:
                        await trigger_refresh(configured_id)
                    except HTTPException as exc:
                        configured = registry.get(configured_id) or {}
                        config_id = str(configured.get("config_id") or configured_id)
                        failures[config_id] = {
                            "config_id": config_id,
                            "device_id": str(
                                configured.get("device_id") or configured_id
                            ),
                            "status_code": exc.status_code,
                            "available": False,
                        }
            entries = dict(
                entry
                for configured_id in registry.ids()
                if str((registry.get(configured_id) or {}).get("config_id") or configured_id)
                not in failures
                and (entry := _identity_addressed_entry(configured_id)) is not None
            )
            return {
                "entries": entries,
                "failures": failures,
                "state_scope": "identity-addressed",
            }
        device_id = primary_device["device_id"]

    entry_id = resolve_entry_id(device_id)
    if entry_id is None:
        raise HTTPException(status_code=404, detail=f"No state available for device '{device_id}'")

    if refresh or (
        entry_id not in registry.state_snapshots and registry.get(entry_id) is not None
    ):
        await trigger_refresh(entry_id)

    entry = _identity_addressed_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"No state available for device '{device_id}'")
    identity, payload = entry
    return {
        "entries": {identity: payload},
        "state_scope": "identity-addressed",
    }
