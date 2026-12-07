from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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
from .manual_schedule import StreamSnapshot, evaluate_schedule
from .native import pull_only
from .persistence import ScheduleStore
from .schemas import DeviceConfig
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
        os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3")
    )
)
capabilities = CAPABILITIES
commands = COMMANDS

_clock: Callable[[], datetime] = lambda: datetime.now(UTC)
_store_override: ScheduleStore | None = None
_refresh_limit = asyncio.Semaphore(4)


def set_clock(clock: Callable[[], datetime]) -> None:
    global _clock
    _clock = clock


def set_store(store: ScheduleStore | None) -> None:
    global _store_override
    _store_override = store


def schedule_store() -> ScheduleStore:
    if _store_override is not None:
        return _store_override
    return ScheduleStore(
        Path(os.getenv("PIPHI_SCHEDULE_DB_PATH", "./data/manual-schedules.sqlite3"))
    )


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "host": "manual-schedule",
        "alias": config.alias,
        "config": config.model_dump(mode="json"),
    }


def stream_device_id(entry: dict[str, Any], stream_id: str) -> str:
    return f"{entry['config_id']}:{stream_id}"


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


def _snapshot_metrics(snapshots: list[StreamSnapshot]) -> dict[str, Any]:
    upcoming = [item for item in snapshots if item.next_collection_date is not None]
    earliest = min(upcoming, key=lambda item: (item.next_collection_date or "", item.stream_id)) if upcoming else None
    metrics: dict[str, Any] = {
        "connected": True,
        "source_status": "manual",
        "schedule_stale": not upcoming,
        "stream_count": len(snapshots),
        "streams": [asdict(item) for item in snapshots],
    }
    if earliest is not None:
        metrics.update(
            {
                "next_collection_date": earliest.next_collection_date,
                "next_collection_type": earliest.waste_type,
                "days_until_collection": earliest.days_until_collection,
            }
        )
    previous = [item for item in snapshots if item.previous_collection_date is not None]
    if previous:
        latest = max(previous, key=lambda item: (item.previous_collection_date or "", item.stream_id))
        metrics.update(
            {
                "previous_collection_date": latest.previous_collection_date,
                "previous_collection_type": latest.waste_type,
            }
        )
    return metrics


async def apply_config(
    config: DeviceConfig,
    *,
    persist: bool = True,
    emit_event: bool = True,
) -> None:
    """Validate and persist before replacing a live entry (transactional reconfigure)."""
    entry = make_entry(config)
    snapshots = evaluate_schedule(config.streams, config.schedule_timezone, now=_clock())
    metrics = _snapshot_metrics(snapshots)
    if persist:
        store = schedule_store()
        store.migrate()
        store.save(entry["config_id"], config.model_dump(mode="json"), _clock().isoformat())
    registry.set(entry["config_id"], entry)
    registry.update_state(
        entry["config_id"], metrics, device_id=entry["device_id"]
    )
    entry["next_poll_at"] = time.monotonic() + 900
    if emit_event:
        append_runtime_event(
            "runtime.config.applied",
            entry,
            {"stream_count": len(config.streams), "source_status": "manual"},
        )


async def refresh_entry(entry: dict[str, Any]) -> dict[str, Any]:
    config = DeviceConfig.model_validate(entry["config"])
    snapshots = evaluate_schedule(config.streams, config.schedule_timezone, now=_clock())
    metrics = _snapshot_metrics(snapshots)
    registry.update_state(entry["config_id"], metrics, device_id=entry["device_id"])
    entry["next_poll_at"] = time.monotonic() + 900
    if pull_only():
        return metrics
    task = schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=runtime.auth,
        config_id=str(entry["config_id"]),
        device_id=str(entry["device_id"]),
        container_id=entry.get("container_id"),
        metrics=metrics,
        units={"days_until_collection": "days"},
    )
    if task is not None:
        task.add_done_callback(
            lambda completed: completed.exception() if not completed.cancelled() else None
        )
    return metrics


async def _bounded_refresh(entry: dict[str, Any]) -> None:
    async with _refresh_limit:
        try:
            await asyncio.wait_for(refresh_entry(entry), timeout=5)
        except (TimeoutError, ValueError):
            registry.update_state(
                entry["config_id"],
                {"connected": False, "source_status": "manual", "reason": "schedule_evaluation_failed"},
                device_id=entry["device_id"],
            )


async def poll_manual_schedules() -> None:
    while True:
        await asyncio.sleep(60)
        now = time.monotonic()
        due = [
            entry
            for entry in list(registry.entries.values())
            if entry.get("next_poll_at", 0) <= now
        ]
        if due:
            await asyncio.gather(*(_bounded_refresh(entry) for entry in due))


async def restore_configs() -> None:
    store = schedule_store()
    store.migrate()
    for payload in store.load_all():
        await apply_config(DeviceConfig.model_validate(payload), persist=False, emit_event=False)


async def remove_config(config_id: str) -> bool:
    # A native restart leaves saved schedules inactive until explicit reapply.
    # Deconfiguration must still erase that selected durable configuration.
    store = schedule_store()
    store.migrate()
    deleted = store.delete(config_id)
    removed = registry.remove(config_id)
    if removed is not None:
        append_runtime_event(
            "runtime.config.removed",
            removed,
            {"source_status": "manual"},
        )
    return deleted or removed is not None


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():

        async def handler(request, *, _command_name=command_name):
            target = getattr(request, "target", None)
            target = target if isinstance(target, dict) else {}
            config_id = str(request.config_id or target.get("config_id") or "")
            if not config_id:
                raise ValueError("A configured schedule target is required")
            entry = registry.get(config_id)
            if entry is None:
                raise ValueError("Unknown configured collection schedule")
            metrics = await refresh_entry(entry)
            event = append_runtime_event(
                "runtime.command.received",
                entry,
                {"command": _command_name, "config_id": config_id},
            )
            return {
                "event": event,
                "command": _command_name,
                "device_id": entry["device_id"],
                "config_id": config_id,
                "schedule_stale": metrics["schedule_stale"],
            }

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


_register_automation_actions()


async def _refresh_all_state() -> None:
    await asyncio.gather(
        *(refresh_entry(entry) for entry in list(registry.entries.values()))
    )


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
