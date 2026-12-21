from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationActionRequest, AutomationActionResult, AutomationRegistry,
    SQLiteAutomationIdempotencyStore, build_local_event_record, build_runtime_identity,
    create_runtime_starter, schedule_telemetry_delivery,
)
from pydantic import PrivateAttr, ValidationError

from .contract import CAPABILITIES, COMMANDS
from .persistence import RuntimeStore
from .provider import MIN_POLL_SECONDS, MetNoClient, ProviderError, location_id, normalize, retry_deadline
from .schemas import DeviceConfig
from .scope import matches_scope, provisioned_container, provisioned_integration
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION

logger = logging.getLogger(__name__)
MAX_CONFIGS = 32
MAX_CONCURRENT_REFRESHES = 4
MAX_BACKGROUND_TASKS = 32
UTC_NOW = lambda: datetime.now(UTC)

starter = create_runtime_starter(integration_id=INTEGRATION_ID, integration_name=INTEGRATION_NAME, version=INTEGRATION_VERSION)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
config_sync = starter.config_sync
capabilities = CAPABILITIES
commands = COMMANDS

provider = MetNoClient()
_config_lock = asyncio.Lock()
_refresh_slots = asyncio.Semaphore(MAX_CONCURRENT_REFRESHES)
_background_tasks: set[asyncio.Task[Any]] = set()


def _store() -> RuntimeStore:
    return RuntimeStore(os.getenv("PIPHI_MET_NO_STATE_PATH", "./data/met-no-runtime.json"))


def _state_for(config_id: str) -> dict[str, Any]:
    value = registry.state_snapshots.get(config_id, {}).get("state", {})
    return dict(value) if isinstance(value, dict) else {}


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    config = config.model_copy(update={
        "container_id": provisioned_container(runtime.auth),
        "integration_id": provisioned_integration(),
    })
    identity = build_runtime_identity(config)
    stable_id = location_id(config.latitude, config.longitude, config.elevation_m)
    return {**identity, "device_id": stable_id, "location_id": stable_id, "alias": config.alias, "config": config.model_dump(mode="json"), "failures": 0}


def append_runtime_event(event_type: str, device: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    event = build_local_event_record(event_type=event_type, device=device, payload=payload or {}, source=INTEGRATION_ID, severity="info")
    registry.append_event(event)
    return event


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    return entry


def _persist() -> None:
    entries = {}
    for config_id, entry in registry.entries.items():
        entries[config_id] = {"config": entry["config"], "state": _state_for(config_id), "cache": entry.get("cache", {}), "next_fetch_at": entry.get("next_fetch_at")}
    _store().save(entries)


def restore_persisted_state() -> int:
    container = provisioned_container(runtime.auth)
    if not container:
        return 0
    snapshot = _store().load()
    if not matches_scope({k: v for k, v in snapshot.items() if k != "entries"}, container, raw=True):
        return 0
    restored = 0
    for config_id, saved in snapshot["entries"].items():
        try:
            if not matches_scope(saved, container):
                raise ValueError("foreign runtime scope")
            config = DeviceConfig.model_validate(saved["config"])
            if "PIPHI_INTEGRATION_ID" in os.environ and config.integration_id != provisioned_integration():
                raise ValueError("unbound persisted integration")
            if config.container_id != container or (config.config_id or config.id) != config_id:
                raise ValueError("unbound persisted location")
            entry = make_entry(config)
        except (KeyError, TypeError, ValueError, HTTPException):
            logger.warning("met_no_persisted_entry_rejected config_id=%s", config_id)
            continue
        entry["cache"] = saved.get("cache", {})
        entry["next_fetch_at"] = saved.get("next_fetch_at") or UTC_NOW().isoformat()
        registry.set(config_id, entry)
        state = saved.get("state") if isinstance(saved.get("state"), dict) else {}
        if state:
            state = {**state, "connected": False, "data_stale": True, "stale_reason": "restored_last_good"}
        registry.update_state(config_id, state, device_id=entry["device_id"])
        restored += 1
    return restored


def _schedule_telemetry(entry: dict[str, Any], state: dict[str, Any]) -> None:
    current = state.get("current", {})
    metrics = {"connected": state.get("connected"), "data_stale": state.get("data_stale"), **current}
    task = schedule_telemetry_delivery(process_state=runtime.process_state, telemetry_client=telemetry, auth_context=runtime.auth, config_id=str(entry["config_id"]), device_id=str(entry["device_id"]), container_id=entry.get("container_id"), metrics={k: v for k, v in metrics.items() if v is not None}, units={key: value["unit"] for key, value in CAPABILITIES.items() if key in metrics and value.get("kind") == "sensor"})
    if task is None:
        return
    if len(_background_tasks) >= MAX_BACKGROUND_TASKS:
        task.cancel(); return
    _background_tasks.add(task)
    task.add_done_callback(_finish_background_task)


def _finish_background_task(task: asyncio.Task[Any]) -> None:
    _background_tasks.discard(task)
    if task.cancelled():
        return
    try:
        task.result()
    except Exception:
        logger.exception("met_no_background_task_failed")


async def cancel_background_tasks() -> None:
    tasks = list(_background_tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _require_current(entry: dict[str, Any]) -> None:
    owner = provisioned_container(runtime.auth)
    if (
        not owner or entry.get("container_id") != owner
        or entry["config"].get("container_id") != owner
        or entry.get("integration_id") != provisioned_integration()
        or not matches_scope(entry["config"], owner)
    ):
        raise HTTPException(403, "invalid runtime scope")
    if registry.get(entry["config_id"]) is not entry:
        raise HTTPException(409, "Forecast configuration changed")


async def _fetch_state(
    config: DeviceConfig, cached: dict[str, Any] | None, now: datetime,
    *, entry: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    async with _refresh_slots:
        if entry is not None:
            _require_current(entry)
        result = await provider.fetch(latitude=config.latitude, longitude=config.longitude, elevation_m=config.elevation_m, cached=cached, now=now)
    normalized = normalize(result.payload, config.timezone, now)
    state = {**normalized, "connected": True, "data_stale": False, "fetched_at": now.isoformat(), "provider_revalidated": result.not_modified, "attribution": "Data from MET Norway (CC BY 4.0)", "license_url": "https://creativecommons.org/licenses/by/4.0/"}
    cache = {"payload": result.payload, "etag": result.etag, "last_modified": result.last_modified}
    return state, cache, result.next_fetch_at.isoformat()


async def apply_config(config: DeviceConfig) -> None:
    """Validate first and atomically replace a configuration."""
    async with _config_lock:
        if not matches_scope(config.model_dump(), provisioned_container(runtime.auth)):
            raise HTTPException(403, "invalid runtime scope")
        config_id = str(config.config_id or config.id)
        stable_id = location_id(config.latitude, config.longitude, config.elevation_m)
        for existing_id, existing in registry.entries.items():
            if existing_id != config_id and existing.get("location_id") == stable_id:
                raise HTTPException(status_code=409, detail="This MET Norway location is already configured")
        if config_id not in registry.entries and len(registry.ids()) >= MAX_CONFIGS:
            raise HTTPException(status_code=409, detail="Maximum configured location count reached")
        old = registry.get(config_id)
        cached = old.get("cache") if old and old.get("location_id") == stable_id else None
        try:
            state, cache, next_fetch_at = await _fetch_state(config, cached, UTC_NOW())
        except (ProviderError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=f"MET Norway validation failed: {getattr(exc, 'kind', 'invalid_forecast')}") from exc
        entry = make_entry(config)
        entry.update(cache=cache, next_fetch_at=next_fetch_at)
        registry.set(config_id, entry)
        registry.update_state(config_id, state, device_id=entry["device_id"])
        _persist(); _schedule_telemetry(entry, state)
        append_runtime_event("runtime.config.applied", entry, {"reconfigured": old is not None, "location_id": stable_id})


async def refresh_entry(entry: dict[str, Any], *, force_due: bool = False) -> dict[str, Any]:
    _require_current(entry)
    config = DeviceConfig.model_validate(entry["config"])
    now = UTC_NOW()
    due = datetime.fromisoformat(entry.get("next_fetch_at") or now.isoformat())
    if now < due and not force_due:
        return _state_for(entry["config_id"])
    try:
        state, cache, next_fetch_at = await _fetch_state(config, entry.get("cache"), now, entry=entry)
    except (ProviderError, ValueError) as exc:
        async with _config_lock:
            _require_current(entry)
            entry["failures"] = min(int(entry.get("failures", 0)) + 1, 7)
            headers = getattr(exc, "headers", {})
            deadline = retry_deadline(headers, now, entry["failures"])
            entry["next_fetch_at"] = deadline.isoformat()
            previous = _state_for(entry["config_id"])
            state = {**previous, "connected": False, "data_stale": True, "last_fetch_attempt_at": now.isoformat(), "stale_reason": getattr(exc, "kind", "normalization_failed"), "provider_status": getattr(exc, "status", None)}
            registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
            _persist()
            return state
    async with _config_lock:
        _require_current(entry)
        recovered = bool(_state_for(entry["config_id"]).get("data_stale"))
        entry.update(cache=cache, next_fetch_at=next_fetch_at, failures=0)
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        _persist(); _schedule_telemetry(entry, state)
    if recovered:
        append_runtime_event("weather.forecast.recovered", entry, {"source_updated_at": state.get("source_updated_at")})
    return state


async def _refresh_entry_isolated(entry: dict[str, Any]) -> None:
    try:
        await refresh_entry(entry)
    except asyncio.CancelledError:
        raise
    except HTTPException:
        # Superseded or unowned work is not a provider outage.
        return
    except Exception:
        logger.exception("met_no_refresh_failed config_id=%s", entry.get("config_id"))
        async with _config_lock:
            if registry.get(entry.get("config_id")) is not entry:
                return
            now = UTC_NOW()
            previous = _state_for(entry["config_id"])
            state = {**previous, "connected": False, "data_stale": True, "last_fetch_attempt_at": now.isoformat(), "stale_reason": "unexpected_refresh_error"}
            entry["next_fetch_at"] = retry_deadline({}, now, int(entry.get("failures", 0)) + 1).isoformat()
            entry["failures"] = min(int(entry.get("failures", 0)) + 1, 7)
            registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
            _persist()


async def poll_forecasts_once() -> None:
    now = UTC_NOW()
    due: list[dict[str, Any]] = []
    for entry in list(registry.entries.values()):
        try:
            if datetime.fromisoformat(entry.get("next_fetch_at") or now.isoformat()) <= now:
                due.append(entry)
        except (TypeError, ValueError):
            await _refresh_entry_isolated(entry)
    for offset in range(0, len(due), MAX_CONCURRENT_REFRESHES):
        await asyncio.gather(*(_refresh_entry_isolated(entry) for entry in due[offset:offset + MAX_CONCURRENT_REFRESHES]))


async def poll_forecasts() -> None:
    while True:
        await asyncio.sleep(30 + random.uniform(0, 30))
        try:
            await poll_forecasts_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("met_no_poll_iteration_failed")


async def remove_config(config_id: str) -> bool:
    async with _config_lock:
        entry = registry.remove(config_id)
        if entry is None:
            return False
        _persist(); append_runtime_event("runtime.config.removed", entry, {"location_id": entry.get("location_id")})
        return True


class _RefreshRequest(AutomationActionRequest):
    # Server-only references survive the SDK's shallow idempotency-key copy,
    # but are never supplied by the caller or serialized into the ledger.
    _entry: dict[str, Any] = PrivateAttr()
    _intent: str = PrivateAttr()


class ForecastActions(AutomationRegistry):
    async def dispatch(self, request, *, idempotency_key=None) -> AutomationActionResult:
        if isinstance(request, AutomationActionRequest):
            request = request.model_dump()
        if not matches_scope(request, provisioned_container(runtime.auth)):
            raise HTTPException(403, "invalid runtime scope")
        try:
            action = _RefreshRequest.model_validate(request)
        except ValidationError as exc:
            raise HTTPException(422, "Invalid refresh request") from exc
        target = getattr(action, "target", {})
        if not isinstance(target, dict):
            raise HTTPException(404, "Unknown configured location")
        config_id = action.config_id or target.get("config_id") or ""
        if not isinstance(config_id, str):
            raise HTTPException(404, "Unknown configured location")
        entry = get_entry_or_404(config_id)
        _require_current(entry)
        for selector in (request, target):
            for key, value in selector.items():
                name = key.lower().replace("_", "").replace("-", "")
                if name == "configid" and value not in (None, config_id):
                    raise HTTPException(404, "Unknown configured location")
                if name in ("deviceid", "entityid") and value not in (None, entry["device_id"]):
                    raise HTTPException(404, "Unknown configured location")
        action._entry = entry
        intent = [
            entry["integration_id"], entry["container_id"], action.command, config_id,
            entry["device_id"], entry["config"], action.args,
        ]
        action._intent = hashlib.sha256(json.dumps(intent, sort_keys=True).encode()).hexdigest()

        # The SDK indexes by command:key and may bypass the handler entirely.
        # Keep that key so a conflicting or legacy receipt never starts a fetch.
        result = await super().dispatch(action, idempotency_key=idempotency_key)
        _require_current(entry)
        if result.replayed and (
            result.metadata.get("forecast_intent_v1") != action._intent
            or result.result.get("config_id") != config_id
            or result.result.get("device_id") != entry["device_id"]
        ):
            raise HTTPException(409, "Forecast receipt does not match this request")
        metadata = dict(result.metadata)
        metadata.pop("forecast_intent_v1", None)
        return result.model_copy(update={"metadata": metadata})


automations = ForecastActions()


def scoped_automations() -> AutomationRegistry:
    if not provisioned_container(runtime.auth):
        raise HTTPException(503, "runtime authentication is not configured")
    if automations.idempotency_store is None:
        automations.idempotency_store = SQLiteAutomationIdempotencyStore(
            os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3")
        )
    return automations


def _register_action() -> None:
    async def refresh(request: _RefreshRequest):
        entry = request._entry
        state = await refresh_entry(entry)
        return AutomationActionResult(
            status="success",
            metadata={"forecast_intent_v1": request._intent},
            result={"config_id": entry["config_id"], "device_id": entry["device_id"],
                    "state": state, "deferred_until": entry.get("next_fetch_at")},
        )
    automations.action("refresh", label="Refresh forecast")(refresh)


_register_action()


async def _refresh_all_state() -> None:
    await asyncio.gather(*(refresh_entry(entry) for entry in list(registry.entries.values())))


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
