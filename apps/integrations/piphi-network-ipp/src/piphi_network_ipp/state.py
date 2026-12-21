from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationRegistry,
    build_local_event_record,
    create_runtime_starter,
    schedule_event_delivery,
    schedule_telemetry_delivery,
)
from pyipp import IPPError

from .client import IPPPrinterClient, PrinterSnapshot
from .contract import CAPABILITIES, COMMANDS
from .persistence import RuntimeStore
from .runtime_auth import check_saved_scope, provisioned_identity
from .schemas import DeviceConfig
from .security import redact
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION

logger = logging.getLogger(__name__)
MAX_CONFIGS = 32
MAX_CONCURRENT_POLLS = 4
MAX_BACKGROUND_TASKS = 64
UTC_NOW = lambda: datetime.now(UTC)

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
events = starter.event_client
config_sync = starter.config_sync
automations = AutomationRegistry()
for _event_type, _label in {
    "runtime.config.applied": "IPP printer configuration applied",
    "runtime.config.removed": "IPP printer configuration removed",
    "printer.unavailable": "Printer became unavailable",
    "printer.recovered": "Printer recovered",
    "printer.state_changed": "Printer state changed",
}.items():
    automations.event(_event_type, label=_label)

capabilities = CAPABILITIES
commands = COMMANDS
client_factory = IPPPrinterClient
_config_lock = asyncio.Lock()
_poll_slots = asyncio.Semaphore(MAX_CONCURRENT_POLLS)
_background_tasks: set[asyncio.Task[Any]] = set()
_operations: set[asyncio.Task[Any]] = set()
_closing = False
_entry_locks: dict[str, asyncio.Lock] = {}


def _store() -> RuntimeStore:
    return RuntimeStore(os.getenv("PIPHI_IPP_STATE_PATH", "/var/lib/piphi/ipp/runtime.json"))


def _config_id(config: DeviceConfig) -> str:
    return str(config.config_id or config.id)


def _owner_scope() -> dict[str, str] | None:
    identity = provisioned_identity(runtime.auth)
    if _closing or identity is None:
        return None
    return {
        "container_id": identity[0],
        "integration_id": os.getenv("PIPHI_INTEGRATION_ID") or INTEGRATION_ID,
    }


def _current_entry(entry: dict[str, Any]) -> bool:
    if registry.get(entry["config_id"]) is not entry:
        return False
    scope = _owner_scope()
    private = entry.get("config_private") or {}
    return scope is not None and all(private.get(key) == value for key, value in scope.items())


def _entry_lock(config_id: str) -> asyncio.Lock:
    return _entry_locks.setdefault(config_id, asyncio.Lock())


def _config_for_storage(config: DeviceConfig) -> dict[str, Any]:
    payload = config.model_dump(mode="json")
    if config.password:
        payload["password"] = config.password.get_secret_value()
    return payload


def _state_for(config_id: str) -> dict[str, Any]:
    value = registry.state_snapshots.get(config_id, {}).get("state", {})
    return dict(value) if isinstance(value, dict) else {}


def _persistable(entry: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    return {"config": entry["config_private"], "uuid": entry["uuid"], "state": state}


def _persist_with(
    replacement: tuple[str, dict[str, Any], dict[str, Any]] | None = None,
    remove: str | None = None,
) -> None:
    saved = {
        config_id: _persistable(entry, _state_for(config_id))
        for config_id, entry in registry.entries.items()
        if config_id != remove and _current_entry(entry)
    }
    if replacement:
        config_id, entry, state = replacement
        saved[config_id] = _persistable(entry, state)
    _store().save(saved)


def _supported_capabilities(snapshot: PrinterSnapshot) -> list[str]:
    supported = [
        "available", "stale", "printer_state", "printer_state_reasons",
        "last_success_at", "last_attempt_at", "freshness_seconds", "refresh",
    ]
    if snapshot.markers:
        supported.append("markers")
    supported.extend(
        name for name in snapshot.supported_counters if name in snapshot.counters
    )
    return supported


def _success_state(snapshot: PrinterSnapshot, now: datetime) -> dict[str, Any]:
    return {
        "available": True,
        "stale": False,
        "printer_state": snapshot.state,
        "printer_state_reasons": list(snapshot.reasons),
        "state_message": snapshot.message,
        "markers": list(snapshot.markers),
        **snapshot.counters,
        "last_success_at": now.isoformat(),
        "last_attempt_at": now.isoformat(),
        "freshness_seconds": 0,
    }


def make_entry(config: DeviceConfig, snapshot: PrinterSnapshot, client: IPPPrinterClient | None) -> dict[str, Any]:
    return {
        "integration_id": INTEGRATION_ID,
        "config_id": _config_id(config),
        "container_id": config.container_id,
        "device_id": f"ipp-{snapshot.uuid}",
        "uuid": snapshot.uuid,
        "serial": snapshot.serial,
        "alias": config.alias,
        "name": snapshot.name,
        "manufacturer": snapshot.manufacturer,
        "model": snapshot.model,
        "firmware": snapshot.firmware,
        "uri_scheme": config.uri.split(":", 1)[0],
        "config_private": _config_for_storage(config),
        "client": client,
        "supported_capabilities": _supported_capabilities(snapshot),
        "next_poll_at": time.monotonic() + config.poll_interval_seconds,
    }


def _track_task(task: asyncio.Task[Any] | None) -> None:
    if task is None:
        return
    if len(_background_tasks) >= MAX_BACKGROUND_TASKS:
        task.cancel()
        logger.warning("ipp_background_task_limit_reached")
        return
    _background_tasks.add(task)
    task.add_done_callback(lambda done: _background_tasks.discard(done))


def append_runtime_event(event_type: str, device: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
    clean = redact(payload or {})
    event = build_local_event_record(
        event_type=event_type, device=device, payload=clean,
        source=INTEGRATION_ID, severity="info",
    )
    registry.append_event(event)
    _track_task(schedule_event_delivery(
        process_state=runtime.process_state, event_client=events,
        auth_context=runtime.auth, event_type=event_type, device=device,
        payload=clean, source=INTEGRATION_ID, severity="info",
    ))
    return event


def _schedule_telemetry(entry: dict[str, Any], state: dict[str, Any]) -> None:
    scalar_metrics = {
        key: value for key, value in state.items()
        if value is None or isinstance(value, (bool, int, float, str))
    }
    _track_task(schedule_telemetry_delivery(
        process_state=runtime.process_state, telemetry_client=telemetry,
        auth_context=runtime.auth, config_id=entry["config_id"],
        device_id=entry["device_id"], container_id=entry.get("container_id"),
        metrics=scalar_metrics,
        units={
            "pages_completed": "pages", "impressions_completed": "impressions",
            "media_sheets_completed": "sheets", "freshness_seconds": "s",
        },
    ))


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="Unknown configured printer")
    return entry


@asynccontextmanager
async def _owner_operation():
    if _closing:
        raise HTTPException(503, "Runtime stopping")
    task = asyncio.current_task()
    assert task is not None
    _operations.add(task)
    try:
        yield
    finally:
        _operations.discard(task)


@_owner_operation()
async def apply_config(config: DeviceConfig) -> None:
    """Probe first, persist next, then atomically replace the live configuration."""
    scope = _owner_scope()
    if scope is None or any(getattr(config, key) not in (None, value) for key, value in scope.items()):
        raise HTTPException(403, "Printer owner changed")
    config = config.model_copy(update=scope)
    async with _config_lock:
        config_id = _config_id(config)
        async with _entry_lock(config_id):
            if _owner_scope() != scope:
                raise HTTPException(403, "Printer owner changed")
            old = registry.get(config_id)
            if old is None and len(registry.ids()) >= MAX_CONFIGS:
                raise HTTPException(status_code=409, detail="Maximum configured printer count reached")
            client: IPPPrinterClient | None = None
            try:
                client = client_factory(config)
                snapshot = await client.fetch()
                if _closing:
                    raise asyncio.CancelledError
            except asyncio.CancelledError:
                if client is not None:
                    with suppress(Exception):
                        await client.close()
                raise
            except Exception as exc:
                if client:
                    await client.close()
                logger.warning("ipp_config_validation_failed error=%s", type(exc).__name__)
                raise HTTPException(status_code=502, detail="IPP printer validation failed") from exc
            if _owner_scope() != scope:
                await client.close()
                raise HTTPException(403, "Printer owner changed")
            if old and old["uuid"] != snapshot.uuid:
                await client.close()
                raise HTTPException(status_code=409, detail="Reconfiguration resolved to a different printer UUID")
            if any(item_id != config_id and item["uuid"] == snapshot.uuid for item_id, item in registry.entries.items()):
                await client.close()
                raise HTTPException(status_code=409, detail="This printer UUID is already configured")

            now = UTC_NOW()
            entry = make_entry(config, snapshot, client)
            current_state = _success_state(snapshot, now)
            try:
                _persist_with((config_id, entry, current_state))
            except Exception:
                await client.close()
                raise
            registry.set(config_id, entry)
            registry.update_state(config_id, current_state, device_id=entry["device_id"])
            if old and old.get("client"):
                await old["client"].close()
            _schedule_telemetry(entry, current_state)
            append_runtime_event("runtime.config.applied", entry, {"reconfigured": old is not None, "transport": entry["uri_scheme"]})


async def _refresh_entry_locked(entry: dict[str, Any]) -> dict[str, Any]:
    if not _current_entry(entry):
        return {}
    previous = _state_for(entry["config_id"])
    now = UTC_NOW()
    try:
        async with _poll_slots:
            # Ownership may have changed while waiting for a polling slot.
            if not _current_entry(entry):
                return {}
            if entry.get("client") is None:
                entry["client"] = client_factory(DeviceConfig.model_validate(entry["config_private"]))
            snapshot = await entry["client"].fetch()
        if snapshot.uuid != entry["uuid"]:
            raise ValueError("Printer UUID changed")
    except Exception as exc:
        if not isinstance(exc, (IPPError, OSError, ValueError, TimeoutError)):
            logger.exception(
                "ipp_poll_unexpected_failure config_id=%s",
                entry["config_id"],
            )
        if not _current_entry(entry):
            return {}
        config = DeviceConfig.model_validate(entry["config_private"])
        entry["next_poll_at"] = time.monotonic() + config.poll_interval_seconds
        last_success = previous.get("last_success_at")
        freshness: int | None = None
        if isinstance(last_success, str):
            try:
                freshness = max(0, int((now - datetime.fromisoformat(last_success)).total_seconds()))
            except ValueError:
                pass
        state = {
            **previous, "available": False,
            "stale": freshness is None or freshness >= config.stale_after_seconds,
            "last_attempt_at": now.isoformat(), "freshness_seconds": freshness,
            "failure_category": type(exc).__name__,
        }
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        _persist_with((entry["config_id"], entry, state))
        if previous.get("available") is True:
            append_runtime_event("printer.unavailable", entry, {"reason": type(exc).__name__})
        return state

    if not _current_entry(entry):
        return {}
    state = _success_state(snapshot, now)
    entry.update(
        name=snapshot.name, serial=snapshot.serial, manufacturer=snapshot.manufacturer,
        model=snapshot.model, firmware=snapshot.firmware,
        supported_capabilities=_supported_capabilities(snapshot),
    )
    config = DeviceConfig.model_validate(entry["config_private"])
    entry["next_poll_at"] = time.monotonic() + config.poll_interval_seconds
    registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
    _persist_with((entry["config_id"], entry, state))
    _schedule_telemetry(entry, state)
    if previous.get("available") is False:
        append_runtime_event("printer.recovered", entry, {"state": snapshot.state})
    if previous and previous.get("printer_state") != snapshot.state:
        append_runtime_event("printer.state_changed", entry, {"from": previous.get("printer_state"), "to": snapshot.state, "reasons": list(snapshot.reasons)})
    return state


@_owner_operation()
async def refresh_entry(entry: dict[str, Any]) -> dict[str, Any]:
    if registry.get(entry["config_id"]) is not entry:
        return {}
    async with _entry_lock(entry["config_id"]):
        return await _refresh_entry_locked(entry)


@_owner_operation()
async def remove_config(config_id: str) -> bool:
    async with _config_lock:
        async with _entry_lock(config_id):
            entry = registry.get(config_id)
            if entry is None:
                return False
            _persist_with(remove=config_id)
            registry.remove(config_id)
            if entry.get("client"):
                await entry["client"].close()
            append_runtime_event("runtime.config.removed", entry, {})
            return True


def restore_persisted_state() -> int:
    scope = _owner_scope()
    if scope is None:
        return 0
    owner = scope["container_id"]
    restored = 0
    for config_id, saved in _store().load()["entries"].items():
        try:
            raw = saved["config"]
            if not isinstance(raw, dict) or any(raw.get(key) != value for key, value in scope.items()):
                continue
            check_saved_scope(saved, owner)
            config = DeviceConfig.model_validate(raw)
            if _config_id(config) != config_id:
                continue
            public = saved.get("state") if isinstance(saved.get("state"), dict) else {}
            uuid = str(saved["uuid"])
            snapshot = PrinterSnapshot(
                uuid=uuid, serial=None, name=str(config.alias or "IPP printer"),
                manufacturer=None, model=None, firmware=None,
                state=str(public.get("printer_state") or "unknown"), reasons=(), message=None,
                markers=tuple(public.get("markers") or ()), counters={
                    key: public.get(key) for key in (
                        "pages_completed", "impressions_completed", "media_sheets_completed",
                        "monochrome_impressions_completed", "color_impressions_completed",
                    )
                }, supported_counters=(),
            )
            entry = make_entry(config, snapshot, None)
            state = {**public, "available": False, "stale": True, "failure_category": "restored_last_good"}
            registry.set(config_id, entry)
            registry.update_state(config_id, state, device_id=entry["device_id"])
            restored += 1
        except (KeyError, TypeError, ValueError, RecursionError) as exc:
            logger.warning("ipp_persisted_entry_rejected config_id=%s error=%s", config_id, type(exc).__name__)
    return restored


async def poll_printers() -> None:
    while True:
        await asyncio.sleep(5)
        now = time.monotonic()
        due = [entry for entry in list(registry.entries.values()) if entry.get("next_poll_at", 0) <= now]
        results = await asyncio.gather(
            *(refresh_entry(entry) for entry in due),
            return_exceptions=True,
        )
        for entry, result in zip(due, results, strict=True):
            if isinstance(result, BaseException) and not isinstance(result, asyncio.CancelledError):
                logger.error(
                    "ipp_poll_entry_isolated config_id=%s error=%s",
                    entry["config_id"],
                    type(result).__name__,
                )


def mark_polling_task_dead(reason: str = "poll_task_stopped") -> None:
    """Make task death visible without discarding the last good snapshot."""
    now = UTC_NOW()
    for config_id, entry in list(registry.entries.items()):
        if not _current_entry(entry):
            continue
        previous = _state_for(config_id)
        config = DeviceConfig.model_validate(entry["config_private"])
        freshness: int | None = None
        last_success = previous.get("last_success_at")
        if isinstance(last_success, str):
            try:
                freshness = max(
                    0,
                    int((now - datetime.fromisoformat(last_success)).total_seconds()),
                )
            except ValueError:
                pass
        failed = {
            **previous,
            "available": False,
            "stale": freshness is None or freshness >= config.stale_after_seconds,
            "last_attempt_at": now.isoformat(),
            "freshness_seconds": freshness,
            "failure_category": reason,
        }
        registry.update_state(config_id, failed, device_id=entry["device_id"])
        try:
            _persist_with((config_id, entry, failed))
        except Exception:
            logger.exception("ipp_poll_task_death_persist_failed config_id=%s", config_id)


async def shutdown() -> None:
    global _closing, _config_lock, _poll_slots
    _closing = True
    entries = list(registry.entries.values())
    registry.entries.clear()
    pending = (_operations | _background_tasks | runtime.process_state.background_tasks) - {
        asyncio.current_task()
    }
    try:
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    finally:
        clients = []
        for entry in entries:
            entry.pop("config_private", None)
            client = entry.pop("client", None)
            if client is not None:
                clients.append(client)
        _operations.clear()
        _background_tasks.clear()
        runtime.process_state.background_tasks.clear()
        _entry_locks.clear()
        _config_lock = asyncio.Lock()
        _poll_slots = asyncio.Semaphore(MAX_CONCURRENT_POLLS)
        registry.state_snapshots.clear()
        registry.recent_events.clear()
        runtime.set_current_generation(None)
        runtime.auth.container_id = runtime.auth.internal_token = ""
        try:
            await asyncio.gather(*(client.close() for client in clients), return_exceptions=True)
        finally:
            _closing = False


async def _refresh_action(request) -> dict[str, Any]:
    target = request.target if isinstance(request.target, dict) else {}
    config_id = str(request.config_id or target.get("config_id") or "")
    entry = registry.get(config_id)
    if entry is None:
        raise ValueError("Unknown configured printer")
    state = await refresh_entry(entry)
    if not state.get("available"):
        raise RuntimeError("Printer is unavailable")
    return {"config_id": config_id, "device_id": entry["device_id"], "state": state}


automations.action("refresh", label="Read current printer attributes")(_refresh_action)


async def _refresh_all_state() -> None:
    await asyncio.gather(*(refresh_entry(entry) for entry in list(registry.entries.values())))


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
