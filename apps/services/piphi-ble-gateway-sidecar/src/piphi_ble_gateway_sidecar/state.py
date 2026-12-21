from __future__ import annotations

import os
from typing import Any

from fastapi import HTTPException

from piphi_runtime_kit_python import (
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
)

from .contract import CAPABILITIES, COMMANDS
from .gateway import gateway
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION
from .privacy import redact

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


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "alias": config.alias,
        "config": redact({"id": config.id, "alias": config.alias, "service_name": config.service_name}),
    }


def append_runtime_event(
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    event = build_local_event_record(
        event_type=event_type,
        device=device,
        payload=redact(payload or {}),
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
    existing_ids = [item for item in registry.ids() if item != entry["config_id"]]
    if existing_ids:
        raise HTTPException(status_code=409, detail="BLE gateway is a singleton platform service")
    diagnostics = await gateway.diagnostics()
    registry.set(config.id, entry)
    _update_snapshot(entry, diagnostics)
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"alias": config.alias},
    )


def _update_snapshot(entry: dict[str, Any], diagnostics: dict[str, Any]) -> None:
    consumers = list(diagnostics.get("consumers", {}).values())
    platform = diagnostics.get("platform_capabilities", {})
    registry.update_state(
        entry["config_id"],
        {
            "service_available": gateway.service_available,
            "receiver_healthy": gateway.receiver_healthy,
            "scanner_state": gateway.scanner_state,
            "scan_mode": gateway.scan_mode,
            "observations_received_total": gateway.observations_received,
            "observations_deduplicated_total": gateway.observations_deduplicated,
            "last_observation_age_ms": diagnostics.get("last_observation_age_ms"),
            "reconnects": gateway.reconnects,
            "queue_depth": sum(int(item.get("queue_depth", 0)) for item in consumers),
            "queue_capacity": sum(int(item.get("queue_capacity", 0)) for item in consumers),
            "queue_high_water": max((int(item.get("queue_high_water", 0)) for item in consumers), default=0),
            "drops": sum(int(item.get("drops", 0)) for item in consumers),
            "coalesces": sum(int(item.get("coalesces", 0)) for item in consumers),
            "decrypt_failures": sum(int(item.get("decrypt_failures", 0)) for item in consumers),
            "scanner_callback_drops": int(diagnostics.get("scanner_callback_drops", 0)),
            "adapter_count": platform.get("adapter_count"),
            "adapter_powered": platform.get("adapter_powered"),
            "adapter_discovering": platform.get("adapter_discovering"),
            "rfkill_soft_blocked": platform.get("rfkill_soft_blocked"),
            "rfkill_hard_blocked": platform.get("rfkill_hard_blocked"),
            "alias": entry["alias"],
            "config_id": entry["config_id"],
        },
        device_id=entry["device_id"],
    )


async def remove_config(config_id: str) -> bool:
    entry = registry.remove(config_id)
    if entry is None:
        return False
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
            config_id = request.config_id
            entry = registry.get(config_id)
            if entry is None or entry["device_id"] != request.device_id:
                return AutomationActionResult.failure("Unknown BLE gateway")
            device_id = entry["device_id"]
            try:
                diagnostics = await gateway.diagnostics()
                if registry.get(config_id) is not entry:
                    return AutomationActionResult.failure("BLE gateway configuration changed")
                _update_snapshot(entry, diagnostics)
            except Exception:
                return AutomationActionResult.failure("BLE gateway diagnostics unavailable")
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
                "refreshed": True,
                "event": event,
                "command": _command_name,
                "device_id": device_id,
                "config_id": config_id,
                "target": target,
                "params": request.args,
            }

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


_register_automation_actions()
