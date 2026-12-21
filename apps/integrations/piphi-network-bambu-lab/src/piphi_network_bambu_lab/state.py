from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    schedule_telemetry_delivery,
)

from .contract import CAPABILITIES, COMMANDS
from .mqtt_client import PrinterMqttSession
from .report import normalize_print_report
from .schemas import DeviceConfig, check_legacy_selection
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
config_sync = starter.config_sync
automations = AutomationRegistry(
    idempotency_store=SQLiteAutomationIdempotencyStore(
        Path(os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3"))
    )
)

capabilities = CAPABILITIES
commands = COMMANDS
MASKED_SECRETS = {"********", "••••••••"}
_sessions: dict[str, PrinterMqttSession] = {}
_reports: dict[str, dict[str, Any]] = {}
_operations: set[asyncio.Task[Any]] = set()
_closing = False


@dataclass(slots=True)
class BambuRuntimeData:
    configs: dict[str, DeviceConfig] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    config_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


runtime_data = BambuRuntimeData()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _device_id(config: DeviceConfig) -> str:
    digest = sha256(f"{INTEGRATION_ID}:{config.serial}".encode()).hexdigest()[:20]
    return f"{INTEGRATION_ID}:{digest}"


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    # Never retain the access code or a model_dump of the submitted config in
    # the public registry; /state returns registry entries verbatim.
    return {
        **identity,
        "device_id": _device_id(config),
        "serial_suffix": config.serial[-4:] if config.serial else None,
        "model": config.model,
        "alias": config.alias or None,
        "simulation_mode": False,
        "availability": "connecting",
        "consecutive_failures": 0,
        "last_error_category": None,
        "last_success_at": None,
    }


def append_runtime_event(
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    event = build_local_event_record(
        event_type=event_type,
        device=device,
        payload=payload or {},
        source=INTEGRATION_ID,
        severity="info",
    )
    registry.append_event(event)
    return event


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    return entry


def current_state(config_id: str) -> dict[str, Any]:
    return dict(registry.state_snapshots.get(config_id, {}).get("state", {}))


async def record_report(config_id: str, payload: dict[str, Any]) -> None:
    entry = registry.get(config_id)
    if entry is None:
        return
    result = normalize_print_report(payload, _reports.get(config_id))
    if result is None:
        return
    result["simulation_mode"] = False
    was_unavailable = entry.get("availability") in {"unavailable", "reauth_required"}
    entry.update(
        availability="online",
        consecutive_failures=0,
        last_error_category=None,
        last_success_at=_now(),
    )
    result.update(
        available=True,
        stale=False,
        last_report_at=entry["last_success_at"],
        consecutive_failures=0,
    )
    _reports[config_id] = result
    registry.update_state(config_id, result, device_id=entry["device_id"])
    units = {
        "print_progress_percent": "%",
        "remaining_time_minutes": "min",
        "nozzle_temperature_c": "C",
        "target_nozzle_temperature_c": "C",
        "bed_temperature_c": "C",
        "target_bed_temperature_c": "C",
    }
    schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=runtime.auth,
        config_id=entry["config_id"],
        device_id=entry["device_id"],
        container_id=entry.get("container_id"),
        metrics=result,
        units={key: unit for key, unit in units.items() if key in result},
    )
    if was_unavailable:
        append_runtime_event("device.restored", entry)


async def mark_offline(config_id: str, category: str | None = None) -> None:
    entry = registry.get(config_id)
    if entry is None:
        return
    was_online = entry.get("availability") == "online"
    category = category or runtime_data.failures.pop(config_id, "transport_lost")
    failures = int(entry.get("consecutive_failures", 0)) + 1
    entry.update(
        availability="reauth_required" if category == "invalid_auth" else "unavailable",
        consecutive_failures=failures,
        last_error_category=category,
    )
    registry.update_state(
        config_id,
        {
            **current_state(config_id),
            "connected": False,
            "available": False,
            "stale": True,
            "error_category": category,
            "consecutive_failures": failures,
        },
        device_id=entry["device_id"],
    )
    if was_online:
        append_runtime_event("device.unavailable", entry, {"category": category})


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


def _check_binding(config_id: str, device_id: str) -> None:
    current = registry.get(config_id)
    if current is not None and current.get("device_id") != device_id:
        raise HTTPException(status_code=409, detail={"error": "device_identity_mismatch"})
    if any(
        other_id != config_id and item.get("device_id") == device_id
        for other_id, item in registry.entries.items()
    ):
        raise HTTPException(status_code=409, detail={"error": "device_already_configured"})


def preflight_config(config: DeviceConfig) -> DeviceConfig | None:
    """Return the source of masked credentials only for an unchanged LAN target."""
    # model_copy(update=...) bypasses Pydantic validation.
    check_legacy_selection(config.model_extra)
    config_id = str(config.config_id or config.id)
    _check_binding(config_id, _device_id(config))
    if config.access_code is not None and config.access_code.get_secret_value() in MASKED_SECRETS:
        previous = runtime_data.configs.get(config_id)
        if (
            previous is None or previous.serial != config.serial or previous.host != config.host
            or previous.container_id != config.container_id
            or previous.integration_id != config.integration_id
            or previous.access_code is None
        ):
            raise HTTPException(status_code=422, detail={"error": "credentials_required"})
        return previous
    return None


@_owner_operation()
async def apply_config(config: DeviceConfig) -> None:
    previous = preflight_config(config)
    if previous is not None:
        config = config.model_copy(update={"access_code": previous.access_code})
    entry = make_entry(config)
    config_id = entry["config_id"]
    loop = asyncio.get_running_loop()

    async def deliver(callback, *args) -> None:
        # A callback queued by the MQTT thread can outlive its session.
        if _sessions.get(config_id) is session:
            await callback(config_id, *args)

    def enqueue(callback, *args) -> None:
        if _sessions.get(config_id) is session:
            task = asyncio.create_task(deliver(callback, *args))
            _operations.add(task)
            task.add_done_callback(_operations.discard)

    def on_report(payload: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(enqueue, record_report, payload)

    def on_offline() -> None:
        loop.call_soon_threadsafe(enqueue, mark_offline)

    def on_failure(category: str) -> None:
        def remember() -> None:
            if _sessions.get(config_id) is session:
                runtime_data.failures[config_id] = category

        loop.call_soon_threadsafe(remember)

    if config.host is None or config.serial is None or config.access_code is None:
        raise ValueError("validated real printer configuration is incomplete")
    session = PrinterMqttSession(
        host=config.host,
        serial=config.serial,
        access_code=config.access_code.get_secret_value(),
        on_report=on_report,
        on_offline=on_offline,
        on_failure=on_failure,
    )
    try:
        session.start()
        await session.wait_ready()
        old_session = await _register_session(config, entry, session, previous)
    except (Exception, asyncio.CancelledError):
        # Until registration succeeds, shutdown cannot find this candidate.
        with suppress(Exception):
            session.stop()
        raise
    append_runtime_event(
        "runtime.config.applied", entry, {"reconfigured": old_session is not None}
    )
    if old_session is not None:
        old_session.stop()


async def _register_session(
    config: DeviceConfig,
    entry: dict[str, Any],
    session: PrinterMqttSession,
    credential_source: DeviceConfig | None,
) -> PrinterMqttSession | None:
    config_id = entry["config_id"]
    async with runtime_data.config_lock:
        lock = runtime_data.locks.setdefault(config_id, asyncio.Lock())
        async with lock:
            # A different update may have completed while MQTT was connecting.
            if _closing:
                raise asyncio.CancelledError
            _check_binding(config_id, entry["device_id"])
            previous_entry = registry.get(config_id)
            previous_config = runtime_data.configs.get(config_id)
            if credential_source is not None and previous_config is not credential_source:
                raise HTTPException(status_code=409, detail={"error": "configuration_changed"})
            previous_state = registry.state_snapshots.get(config_id)
            old_session = _sessions.get(config_id)
            try:
                runtime_data.configs[config_id] = config
                _sessions[config_id] = session
                _reports.pop(config_id, None)
                registry.set(config_id, entry)
                registry.update_state(
                    config_id,
                    {
                        "connected": False,
                        "available": False,
                        "stale": True,
                        "simulation_mode": False,
                        "consecutive_failures": 0,
                    },
                    device_id=entry["device_id"],
                )
            except Exception:
                if previous_config is None:
                    runtime_data.configs.pop(config_id, None)
                else:
                    runtime_data.configs[config_id] = previous_config
                if old_session is None:
                    _sessions.pop(config_id, None)
                else:
                    _sessions[config_id] = old_session
                if previous_entry is None:
                    registry.entries.pop(config_id, None)
                else:
                    registry.entries[config_id] = previous_entry
                if previous_state is None:
                    registry.state_snapshots.pop(config_id, None)
                else:
                    registry.state_snapshots[config_id] = previous_state
                raise
            return old_session


@_owner_operation()
async def remove_config(config_id: str) -> bool:
    async with runtime_data.config_lock:
        lock = runtime_data.locks.setdefault(config_id, asyncio.Lock())
        async with lock:
            _reports.pop(config_id, None)
            runtime_data.configs.pop(config_id, None)
            runtime_data.failures.pop(config_id, None)
            session = _sessions.pop(config_id, None)
            if session is not None:
                session.stop()
            entry = registry.remove(config_id)
        runtime_data.locks.pop(config_id, None)
    if entry is None:
        return False
    append_runtime_event("runtime.config.removed", entry)
    return True


async def close_sessions() -> None:
    global _closing
    _closing = True
    sessions = list(_sessions.values())
    _sessions.clear()
    pending = (_operations | runtime.process_state.background_tasks) - {asyncio.current_task()}
    try:
        for task in pending:
            task.cancel()
        for session in sessions:
            with suppress(Exception):
                session.stop()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    finally:
        _operations.clear()
        runtime.process_state.background_tasks.clear()
        _reports.clear()
        runtime_data.configs.clear()
        runtime_data.failures.clear()
        runtime_data.locks.clear()
        runtime_data.config_lock = asyncio.Lock()
        registry.entries.clear()
        registry.state_snapshots.clear()
        registry.recent_events.clear()
        runtime.set_current_generation(None)
        runtime.auth.container_id = runtime.auth.internal_token = ""
        _closing = False


REFRESH_REFUSED = "printer_offline_or_refresh_rate_limited"


def request_refresh(config_id: str) -> bool | None:
    session = _sessions.get(config_id)
    return session.request_full_status() if session is not None else False


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():
        def handler(request, *, _command_name=command_name):
            target = getattr(request, "target", None)
            target = target if isinstance(target, dict) else {}
            config_id = str(request.config_id or target.get("config_id") or "")
            entry = get_entry_or_404(config_id)
            requested_device_id = str(
                getattr(request, "device_id", None) or target.get("device_id") or ""
            ).strip()
            if requested_device_id and requested_device_id != str(entry["device_id"]):
                raise ValueError("Printer target does not match the configured device")
            try:
                requested = request_refresh(config_id)
            except Exception:
                requested = None
            if requested is None:
                return AutomationActionResult.failure(
                    "Printer refresh delivery is uncertain", metadata={"delivery_status": "ambiguous"}
                )
            receipt = {
                "command": _command_name,
                "device_id": entry["device_id"],
                "config_id": config_id,
                "requested": requested,
                "reason": None if requested else REFRESH_REFUSED,
            }
            if not requested:
                return AutomationActionResult(status="failed", result=receipt, error=REFRESH_REFUSED)
            return receipt

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


_register_automation_actions()
