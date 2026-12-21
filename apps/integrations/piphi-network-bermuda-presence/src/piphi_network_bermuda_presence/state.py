from __future__ import annotations

import asyncio
import os
from copy import deepcopy
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationActionResult,
    AutomationRegistry,
    RuntimeConfigSnapshot,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    build_sync_response,
    create_runtime_starter,
)

from .contract import CAPABILITIES, COMMANDS
from .coordinator import PresenceCoordinator, entity_id
from .destination import check_destinations
from .gateway import GatewayError
from .persistence import STORAGE_ERROR, ledger_path, load_state, save_state, verify_managed_storage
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
automations = AutomationRegistry(idempotency_store=SQLiteAutomationIdempotencyStore(ledger_path()))

capabilities = CAPABILITIES
commands = COMMANDS
coordinators: dict[str, PresenceCoordinator] = {}
_configs: dict[str, DeviceConfig] = {}
_persisted_state: dict[str, dict[str, Any]] = {}
_config_lock = asyncio.Lock()
_persist_task: asyncio.Task[None] | None = None
state_loader = load_state
state_saver = save_state


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "host": config.gateway_url,
        "alias": config.alias,
        "config": config.model_dump(include=set(DeviceConfig.model_fields) - {"api_token"}),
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


def _reject_duplicate_target(entry: dict[str, Any]) -> None:
    candidate_config = entry["config"]
    candidate_gateway = str(entry["host"]).rstrip("/")
    candidate_handles = set(candidate_config["selected_device_handles"])
    for existing_id in registry.ids():
        existing = registry.get(existing_id)
        if existing is None or existing_id == entry["config_id"]:
            continue
        existing_config = existing.get("config", {})
        if str(existing.get("host", "")).rstrip("/") != candidate_gateway:
            continue
        same_consumer = existing_config.get("consumer_id") == candidate_config["consumer_id"]
        overlapping_handles = candidate_handles.intersection(existing_config.get("selected_device_handles", []))
        if same_consumer or overlapping_handles:
            raise HTTPException(
                status_code=409,
                detail=f"BLE presence target is already configured by config_id={existing_id}",
            )


async def apply_config(config: DeviceConfig) -> None:
    async with _config_lock:
        check_destinations((*_configs.values(), config))
        await _apply_config_unlocked(config)


async def _apply_config_unlocked(config: DeviceConfig) -> None:
    entry = make_entry(config)
    config_id = str(entry["config_id"])
    _reject_duplicate_target(entry)

    def transition(event_type, device) -> None:
        append_runtime_event(event_type, entry, {
            "entity_id": entity_id(config_id, device.handle),
            "presence": device.presence,
            "area_id": device.area_id,
        })

    coordinator = PresenceCoordinator(config, transition, on_update=schedule_persist)
    if engine := getattr(coordinator, "engine", None):
        engine.restore_last_good(
            (_persisted_state.get(config_id) or {}).get("devices", {}),
            lambda handle: entity_id(config_id, handle),
        )
    old = coordinators.get(config_id)
    try:
        await coordinator.start()
    except (GatewayError, ValueError):
        same_remote_consumer = bool(
            old is not None
            and old.config.gateway_url.rstrip("/") == config.gateway_url.rstrip("/")
            and old.consumer_id == coordinator.consumer_id
        )
        if same_remote_consumer:
            await coordinator.stop(unregister=False)
        else:
            await coordinator.stop()
        if same_remote_consumer and old is not None and old.client is not None:
            await old.client.register(old.consumer_id, old.config.selected_device_handles)
        raise

    coordinators[config_id] = coordinator
    _configs[config_id] = config
    registry.set(config_id, entry)
    if old is not None:
        same_remote_consumer = (
            old.config.gateway_url.rstrip("/") == config.gateway_url.rstrip("/")
            and old.consumer_id == coordinator.consumer_id
        )
        await old.stop(unregister=not same_remote_consumer)
    registry.update_state(
        config_id,
        {
            "connected": coordinator.gateway_available,
            "coverage_degraded": True,
            "tracking": coordinator.entity_states(),
            "alias": config.alias,
            "config_id": entry["config_id"],
        },
        device_id=entry["device_id"],
    )
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"selected_device_count": len(config.selected_device_handles), "alias": config.alias},
    )
    await persist_runtime_state()


async def remove_config(config_id: str) -> bool:
    async with _config_lock:
        return await _remove_config_unlocked(config_id)


async def _remove_config_unlocked(config_id: str) -> bool:
    coordinator = coordinators.pop(config_id, None)
    if coordinator:
        await coordinator.stop()
    entry = registry.remove(config_id)
    _configs.pop(config_id, None)
    if entry is None:
        return False
    append_runtime_event(
        "runtime.config.removed",
        entry,
        {"alias": entry.get("alias")},
    )
    await persist_runtime_state()
    return True


async def apply_config_snapshot(snapshot: RuntimeConfigSnapshot, *, restored: bool = False) -> dict[str, Any]:
    """Apply one Core generation atomically, restoring remote registrations on failure."""
    async with _config_lock:
        if config_sync.is_stale(snapshot):
            return config_sync.build_stale_response(snapshot=snapshot, active_config_ids=registry.ids())
        incoming = {str(config.config_id or config.id): config for config in snapshot.configs}
        if len(incoming) != len(snapshot.configs):
            raise ValueError("configuration snapshot contains duplicate config IDs")
        # Reject before the first startup or rollback can touch either gateway.
        check_destinations((*_configs.values(), *incoming.values()))
        old_configs = dict(_configs)
        old_events = deepcopy(registry.recent_events)
        old_generation = config_sync.get_current_generation()
        try:
            for config in incoming.values():
                await _apply_config_unlocked(config)
            removed = [config_id for config_id in list(registry.ids()) if config_id not in incoming]
            for config_id in removed:
                await _remove_config_unlocked(config_id)
            generation = config_sync.mark_generation(snapshot.generation)
        except Exception:
            for config_id in list(_configs):
                if config_id not in old_configs:
                    await _remove_config_unlocked(config_id)
            for config in old_configs.values():
                await _apply_config_unlocked(config)
            registry.recent_events.clear()
            registry.recent_events.extend(old_events)
            runtime.process_state.current_generation = old_generation
            raise
        return build_sync_response(
            status="synced", container_id=snapshot.container_id, reason=snapshot.reason,
            generation=generation, applied=list(incoming), removed=removed,
            active_config_ids=registry.ids(), metadata={"atomic": True, "restored": restored},
        )
def _persistable_entries() -> dict[str, dict[str, Any]]:
    return {
        config_id: {
            "devices": {
                entity_id(config_id, handle): {
                    "last_good_presence": device.last_good_presence,
                    "last_seen_at": device.last_seen_at.isoformat() if device.last_seen_at else None,
                }
                for handle, device in coordinator.engine.devices.items()
            }
        }
        for config_id, coordinator in coordinators.items()
        if hasattr(coordinator, "engine")
    }


async def persist_runtime_state() -> None:
    records = _persistable_entries()
    await asyncio.to_thread(state_saver, records)
    _persisted_state.clear()
    _persisted_state.update(deepcopy(records))


def schedule_persist() -> None:
    global _persist_task
    if _persist_task is None or _persist_task.done():
        _persist_task = asyncio.create_task(persist_runtime_state(), name="bermuda-presence-persist")


async def restore_runtime_state() -> None:
    await asyncio.to_thread(verify_managed_storage)
    try:
        records = await asyncio.to_thread(state_loader)
    except (OSError, TypeError, ValueError) as exc:
        if os.getenv("PIPHI_RUNTIME_MODE") == "managed":
            raise RuntimeError(STORAGE_ERROR) from exc
        records = {}
    _persisted_state.clear()
    _persisted_state.update(records)


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():
        def handler(request, *, _command_name=command_name):
            target = getattr(request, "target", None)
            target = target if isinstance(target, dict) else {}
            config_id = request.config_id
            entry = registry.get(config_id)
            coordinator = coordinators.get(config_id)
            if coordinator is None or entry is None or entry["device_id"] != request.device_id:
                return AutomationActionResult.failure("Presence coordinator unavailable")
            device_id = entry["device_id"]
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
            refresh_queued = coordinator.request_refresh()
            return {
                "event": event,
                "command": _command_name,
                "device_id": device_id,
                "config_id": config_id,
                "target": target,
                "params": request.args,
                "refresh_queued": refresh_queued,
                "refresh_coalesced": not refresh_queued,
            }

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


_register_automation_actions()
