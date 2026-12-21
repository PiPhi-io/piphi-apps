from __future__ import annotations

import os
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationRegistry,
    RuntimeConfig,
    RuntimeConfigSnapshot,
    RuntimeConfigSyncResponse,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    validate_typed_configs,
)

from .contract import CAPABILITIES, COMMANDS
from .schemas import DeviceConfig
from .service import PlexRuntimeService
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION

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
plex_service = PlexRuntimeService(
    registry=registry, runtime=runtime, telemetry=telemetry, events=events
)
automations = AutomationRegistry(
    idempotency_store=SQLiteAutomationIdempotencyStore(
        os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3")
    )
)

capabilities = CAPABILITIES
commands = COMMANDS


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=config.integration_id or INTEGRATION_ID)
    return {
        **identity,
        "host": config.host or config.base_url or "plex.tv",
        "alias": config.alias,
        "config": config.model_dump(exclude={"token"}),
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
    entry = make_entry(config)
    await plex_service.configure(config, entry)
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"host": config.host or config.base_url or "plex.tv", "alias": config.alias},
    )


async def remove_config(config_id: str) -> bool:
    entry = registry.get(config_id)
    if entry is None:
        return False
    await plex_service.remove(config_id)
    append_runtime_event(
        "runtime.config.removed",
        entry,
        {"host": entry.get("host"), "alias": entry.get("alias")},
    )
    return True


async def apply_runtime_config_snapshot(
    snapshot: RuntimeConfigSnapshot,
) -> RuntimeConfigSyncResponse:
    typed = snapshot.model_copy(
        update={"configs": validate_typed_configs(snapshot.configs, DeviceConfig)}
    )
    return await config_sync.apply_snapshot(
        snapshot=typed,
        active_config_ids=registry.ids(),
        apply_config=_apply_typed_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


async def _apply_typed_config(config: RuntimeConfig) -> None:
    await apply_config(DeviceConfig.model_validate(config.model_dump()))


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():

        async def handler(request, *, _command_name=command_name):
            target = getattr(request, "target", None)
            target = target if isinstance(target, dict) else {}
            device_id = str(request.device_id or target.get("device_id") or "demo-device")
            config_id = str(request.config_id or target.get("config_id") or device_id)
            entry = registry.get(config_id) or {
                "device_id": device_id,
                "config_id": config_id,
            }
            if _command_name == "refresh":
                result = await plex_service.refresh(config_id)
            else:
                result = {"accepted": True}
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
                "result": result,
            }

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


_register_automation_actions()


async def _refresh_all_state() -> None:
    for config_id in registry.ids():
        await plex_service.refresh(config_id)


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
