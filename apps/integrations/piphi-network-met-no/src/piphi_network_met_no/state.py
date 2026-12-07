from __future__ import annotations

import asyncio
import logging
import os
import random
from pathlib import Path
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import AutomationRegistry, SQLiteAutomationIdempotencyStore, build_local_event_record, build_runtime_identity, create_runtime_starter, schedule_telemetry_delivery

from .contract import CAPABILITIES, COMMANDS
from .persistence import RuntimeStore
from .provider import MIN_POLL_SECONDS, MetNoClient, ProviderError, location_id, normalize, retry_deadline
from .schemas import DeviceConfig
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
automations = AutomationRegistry(idempotency_store=SQLiteAutomationIdempotencyStore(os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3")))
capabilities = CAPABILITIES
commands = COMMANDS

provider = MetNoClient()
_config_lock = asyncio.Lock()
_refresh_slots = asyncio.Semaphore(MAX_CONCURRENT_REFRESHES)
_background_tasks: set[asyncio.Task[Any]] = set()


def _store() -> RuntimeStore:
    configured = os.getenv("PIPHI_MET_NO_STATE_PATH")
    if configured:
        return RuntimeStore(configured)
    if os.name == "nt":
        # The SDK's shared data directory may have inherited permissions. Never
        # change its ACL or silently abandon a previous, potentially sensitive file.
        if Path("./data/met-no-runtime.json").exists():
            raise PermissionError("legacy Windows cache requires explicit private-path migration")
        return RuntimeStore("./data/met-no/runtime.json")
    return RuntimeStore("./data/met-no-runtime.json")


def _state_for(config_id: str) -> dict[str, Any]:
    value = registry.state_snapshots.get(config_id, {}).get("state", {})
    return dict(value) if isinstance(value, dict) else {}


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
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
    restored = 0
    for config_id, saved in _store().load()["entries"].items():
        try:
            config = DeviceConfig.model_validate(saved["config"])
            entry = make_entry(config)
        except (KeyError, TypeError, ValueError):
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
    task = schedule_telemetry_delivery(process_state=runtime.process_state, telemetry_client=telemetry, auth_context=runtime.auth, config_id=str(entry["config_id"]), device_id=str(entry["device_id"]), container_id=entry.get("container_id"), metrics={k: v for k, v in metrics.items() if v is not None}, units={key: value["unit"] for key, value in CAPABILITIES.items() if value.get("kind") == "sensor"})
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


async def _fetch_state(config: DeviceConfig, cached: dict[str, Any] | None, now: datetime) -> tuple[dict[str, Any], dict[str, Any], str]:
    async with _refresh_slots:
        result = await provider.fetch(latitude=config.latitude, longitude=config.longitude, elevation_m=config.elevation_m, cached=cached, now=now)
    normalized = normalize(result.payload, config.timezone, now)
    state = {**normalized, "connected": True, "data_stale": False, "fetched_at": now.isoformat(), "provider_revalidated": result.not_modified, "attribution": "Data from MET Norway (CC BY 4.0)", "license_url": "https://creativecommons.org/licenses/by/4.0/"}
    cache = {"payload": result.payload, "etag": result.etag, "last_modified": result.last_modified}
    return state, cache, result.next_fetch_at.isoformat()


async def apply_config(config: DeviceConfig) -> None:
    """Validate first and atomically replace a configuration."""
    async with _config_lock:
        config_id = str(config.config_id or config.id)
        stable_id = location_id(config.latitude, config.longitude, config.elevation_m)
        for existing_id, existing in registry.entries.items():
            if existing_id != config_id and existing.get("location_id") == stable_id:
                raise HTTPException(status_code=409, detail="This MET Norway location is already configured")
        if config_id not in registry.entries and len(registry.ids()) >= MAX_CONFIGS:
            raise HTTPException(status_code=409, detail="Maximum configured location count reached")
        old = registry.get(config_id)
        cached = old.get("cache") if old and old.get("location_id") == stable_id else None
        now = UTC_NOW()
        # Core may replay configs or edit only local presentation settings.
        # Neither permits bypassing a location's expiry/quota deadline.
        if old and cached and now < datetime.fromisoformat(old.get("next_fetch_at") or now.isoformat()):
            state = _state_for(config_id)
            if config.timezone != old["config"]["timezone"]:
                state = {**state, **normalize(cached["payload"], config.timezone, now)}
            entry = {**old, **make_entry(config), "failures": old.get("failures", 0)}
            registry.set(config_id, entry)
            registry.update_state(config_id, state, device_id=entry["device_id"])
            _persist(); _schedule_telemetry(entry, state)
            append_runtime_event("runtime.config.applied", entry, {"reconfigured": True, "location_id": stable_id})
            return
        try:
            state, cache, next_fetch_at = await _fetch_state(config, cached, now)
        except (ProviderError, ValueError) as exc:
            raise HTTPException(status_code=502, detail=f"MET Norway validation failed: {getattr(exc, 'kind', 'invalid_forecast')}") from exc
        entry = make_entry(config)
        entry.update(cache=cache, next_fetch_at=next_fetch_at)
        registry.set(config_id, entry)
        registry.update_state(config_id, state, device_id=entry["device_id"])
        _persist(); _schedule_telemetry(entry, state)
        append_runtime_event("runtime.config.applied", entry, {"reconfigured": old is not None, "location_id": stable_id})


async def refresh_entry(entry: dict[str, Any], *, force_due: bool = False) -> dict[str, Any]:
    config = DeviceConfig.model_validate(entry["config"])
    now = UTC_NOW()
    due = datetime.fromisoformat(entry.get("next_fetch_at") or now.isoformat())
    if now < due and not force_due:
        return _state_for(entry["config_id"])
    try:
        state, cache, next_fetch_at = await _fetch_state(config, entry.get("cache"), now)
    except (ProviderError, ValueError) as exc:
        async with _config_lock:
            if registry.get(entry["config_id"]) is not entry:
                return _state_for(entry["config_id"])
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
        if registry.get(entry["config_id"]) is not entry:
            return _state_for(entry["config_id"])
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


def _register_action() -> None:
    async def refresh(request):
        target = request.target if isinstance(request.target, dict) else {}
        config_id = str(request.config_id or target.get("config_id") or "")
        entry = registry.get(config_id)
        if entry is None:
            raise ValueError("Unknown configured location")
        state = await refresh_entry(entry)
        return {"config_id": config_id, "device_id": entry["device_id"], "state": state, "deferred_until": entry.get("next_fetch_at")}
    automations.action("refresh", label="Refresh forecast")(refresh)


_register_action()


async def _refresh_all_state() -> None:
    await asyncio.gather(*(refresh_entry(entry) for entry in list(registry.entries.values())))


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
