from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    schedule_telemetry_delivery,
)

from .contract import CAPABILITIES, COMMANDS
from .diy import read_switch_state
from .runtime_auth import installed_id, managed_credentials
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION

logger = logging.getLogger(__name__)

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
        os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3")
    )
)

capabilities = CAPABILITIES
commands = COMMANDS
refresh_locks: dict[str, asyncio.Lock] = {}
_session_integration = ""


def owner_changed() -> bool:
    # A running SDK lifespan owns the registry until shutdown and a new restore.
    return runtime.process_state.core_http_client is not None and (
        installed_id() != _session_integration
        or managed_credentials() != (runtime.auth.container_id, runtime.auth.internal_token)
    )


def reset_runtime_state() -> None:
    global _session_integration
    _session_integration = installed_id()
    refresh_locks.clear()
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    runtime.process_state.current_generation = None
    runtime.auth.container_id = runtime.auth.internal_token = ""


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(
        config, integration_id=installed_id() or config.integration_id or INTEGRATION_ID
    )
    config_id = str(config.config_id or config.id)
    return {
        **identity,
        "config_id": config_id,
        "host": config.host,
        "alias": config.alias,
        "source_identity": f"{config.host}/device/{config.diy_device_id.lower()}",
        "config": config.model_dump(),
        "consecutive_failures": 0,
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


async def apply_config(config: DeviceConfig) -> None:
    if owner_changed():
        raise HTTPException(503, "Runtime identity changed; restart required")
    entry = make_entry(config)
    registry.set(entry["config_id"], entry)
    registry.update_state(
        entry["config_id"],
        {
            "connected": False,
            "available": False,
            "stale": True,
            "alias": config.alias,
            "config_id": entry["config_id"],
        },
        device_id=entry["device_id"],
    )
    if config.diy_device_id:
        await refresh_entry(entry)
    config_id = entry["config_id"]
    if registry.get(config_id) is not entry:
        raise HTTPException(409, "Configuration was superseded during refresh")
    if owner_changed():
        # Discard only our provisional entry, without emitting a removal event.
        registry.remove(config_id)
        refresh_locks.pop(config_id, None)
        raise HTTPException(503, "Runtime identity changed; restart required")
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"alias": config.alias},
    )


async def refresh_entry(entry: dict[str, Any]) -> dict[str, Any]:
    config_id = str(entry["config_id"])
    obsolete = {"connected": False, "available": False, "stale": True}

    def current() -> bool:
        return registry.get(config_id) is entry and not owner_changed()

    if not current():
        return obsolete
    async with refresh_locks.setdefault(config_id, asyncio.Lock()):
        if not current():
            return obsolete
        config = DeviceConfig.model_validate(entry["config"])
        previous_status = str(entry.get("status") or "initializing")
        try:
            is_on = await read_switch_state(config.host, config.diy_device_id)
        except (httpx.HTTPError, ValueError, TypeError, OSError) as exc:
            if not current():
                return obsolete
            logger.warning(
                "sonoff_diy_read_failed config_id=%s error=%s",
                config_id,
                type(exc).__name__,
            )
            failures = int(entry.get("consecutive_failures") or 0) + 1
            entry["consecutive_failures"] = failures
            entry["status"] = "unavailable"
            entry["next_poll_at"] = time.monotonic() + min(900, 60 * (2 ** min(failures - 1, 4)))
            state = {
                **dict(entry.get("last_good") or {}),
                "connected": False,
                "available": False,
                "stale": bool(entry.get("last_good")),
                "reason": "diy_info_failed",
                "consecutive_failures": failures,
            }
            registry.update_state(config_id, state, device_id=entry["device_id"])
            if previous_status not in {"initializing", "unavailable"}:
                append_runtime_event("device.unavailable", entry, {"reason": state["reason"]})
            return state
        if not current():
            return obsolete
        metrics = {
            "connected": True,
            "available": True,
            "stale": False,
            "switch_on": is_on,
            "last_success_at": datetime.now(UTC).isoformat(),
            "consecutive_failures": 0,
        }
        entry["last_good"] = metrics.copy()
        entry["consecutive_failures"] = 0
        entry["status"] = "available"
        registry.update_state(config_id, metrics, device_id=entry["device_id"])
        entry["next_poll_at"] = time.monotonic() + config.poll_interval_seconds
        if previous_status == "unavailable":
            append_runtime_event("device.recovered", entry)
    task = schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=runtime.auth,
        config_id=str(entry["config_id"]),
        device_id=str(entry["device_id"]),
        container_id=entry.get("container_id"),
        metrics=metrics,
        units={},
    )
    if task is not None:
        task.add_done_callback(
            lambda completed: completed.exception() if not completed.cancelled() else None
        )
    return metrics


async def poll_diy_devices() -> None:
    while True:
        await asyncio.sleep(5)
        if owner_changed():
            return
        now = time.monotonic()
        for entry in list(registry.entries.values()):
            if entry.get("next_poll_at", 0) > now:
                continue
            entry["next_poll_at"] = now + 300
            await refresh_entry(entry)


async def remove_config(config_id: str) -> bool:
    entry = registry.remove(config_id)
    if entry is None:
        return False
    refresh_locks.pop(config_id, None)
    append_runtime_event(
        "runtime.config.removed",
        entry,
        {"alias": entry.get("alias")},
    )
    return True


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():

        async def handler(request, *, _command_name=command_name):
            target = getattr(request, "target", None)
            target = target if isinstance(target, dict) else {}
            device_id = str(request.device_id or target.get("device_id") or "demo-device")
            config_id = str(request.config_id or target.get("config_id") or device_id)
            entry = registry.get(config_id)
            if entry is None:
                raise ValueError("Unknown configured DIY device")
            metrics = await refresh_entry(entry)
            if not metrics.get("connected"):
                raise RuntimeError("Sonoff DIY device is unavailable")
            event = append_runtime_event(
                "runtime.command.received",
                entry,
                {
                    "command": _command_name,
                    "device_id": device_id,
                    "entity_id": request.entity_id,
                    "args": request.args,
                    "target": target,
                },
            )
            return {
                "event": event,
                "command": _command_name,
                "device_id": device_id,
                "config_id": config_id,
                "target": target,
                "params": request.args,
                "switch_on": metrics["switch_on"],
            }

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


_register_automation_actions()


async def _refresh_all_state() -> None:
    for entry_id in registry.ids():
        entry = registry.get(entry_id)
        if entry is not None:
            await refresh_entry(entry)


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
