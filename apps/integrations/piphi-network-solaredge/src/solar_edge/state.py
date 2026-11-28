from __future__ import annotations

import json
import os
import datetime as dt
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from piphi_runtime_kit_python import (
    AutomationActionRequest,
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    assert_behaviors_contract,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
)

from .contract import CAPABILITIES, COMMANDS
from .schemas import DeviceConfig
from .service import SolarEdgeRuntimeService
from .solaredge_client import (
    SolarEdgeV2Client,
    SolarEdgeAuthenticationError,
    SolarEdgeClientError,
    SolarEdgeRateLimitError,
    SolarEdgePermissionError,
    SolarEdgeRequestError,
    SolarEdgeTransientError,
)
from .persistence import ConfigStore
from .oauth import SolarEdgeOAuthClient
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
config_store = ConfigStore(os.getenv("PIPHI_SOLAREDGE_CONFIG_STORE_PATH", "./data/solaredge-configs.json"))
oauth_client = SolarEdgeOAuthClient()


async def _token_update(site_id: int, access_token: str, refresh_token: str, expires_at: dt.datetime) -> None:
    for session in solaredge_service._active.values():
        if session.config.site_id == site_id:
            session.config = session.config.model_copy(update={
                "access_token": access_token,
                "refresh_token": refresh_token,
                "token_expires_at": expires_at,
            })
            _persist_configs()
            return


def _client_factory() -> SolarEdgeV2Client:
    return SolarEdgeV2Client(token_update=_token_update)


solaredge_service = SolarEdgeRuntimeService(
    registry=registry,
    runtime=runtime,
    telemetry=telemetry,
    client_factory=_client_factory,
)

_behavior_candidates = (
    Path(__file__).with_name("behaviors.json"),
    Path(__file__).resolve().parents[1] / "behaviors.json",
)
BEHAVIORS = json.loads(next(path for path in _behavior_candidates if path.exists()).read_text())

# Core projects telemetry from this runtime into this canonical event. Declaring
# it here exposes the event schema to the automation SDK without emitting a
# duplicate event alongside every telemetry delivery.
automations.event(
    "device.state_changed",
    label="SolarEdge site state changed",
    data_schema={
        "capabilities": {"type": "array"},
        "changed_metrics": {"type": "array"},
    },
)


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "device_id": f"solaredge-site-{config.site_id}",
        "site_id": config.site_id,
        "alias": config.alias,
        "config": {
            "site_id": config.site_id,
            "alias": config.alias,
            "poll_interval_seconds": config.poll_interval_seconds,
            "summary_interval_seconds": config.summary_interval_seconds,
        },
    }


def _serialize_config(config: DeviceConfig, *, fingerprint: tuple[Any, ...] | None = None) -> dict[str, Any]:
    payload = config.model_dump(mode="json", exclude={"access_token", "refresh_token"})
    payload["access_token"] = config.secret_access_token()
    payload["refresh_token"] = config.secret_refresh_token()
    payload["_last_summary_fingerprint"] = list(fingerprint) if fingerprint is not None else None
    return payload


def _persist_configs() -> None:
    config_store.save([
        _serialize_config(session.config, fingerprint=session.last_summary_fingerprint)
        for session in solaredge_service._active.values()
    ])


async def restore_persisted_configs() -> int:
    restored = 0
    try:
        records = config_store.load()
    except (OSError, ValueError, json.JSONDecodeError):
        return 0
    for record in records:
        try:
            fingerprint_raw = record.pop("_last_summary_fingerprint", None)
            fingerprint = tuple(fingerprint_raw) if isinstance(fingerprint_raw, list) else None
            await apply_config(
                DeviceConfig.model_validate(record), persist=False,
                last_summary_fingerprint=fingerprint,
            )
        except Exception:
            continue
        restored += 1
    return restored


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


async def apply_config(
    config: DeviceConfig,
    *,
    persist: bool = True,
    last_summary_fingerprint: tuple[Any, ...] | None = None,
) -> None:
    entry = make_entry(config)
    config_id = str(entry["config_id"])
    previous = registry.get(config_id)
    previous_session = solaredge_service._active.get(config_id)
    previous_config = previous_session.config if previous_session is not None else None
    registry.set(config_id, entry)
    try:
        await solaredge_service.configure(
            config, entry, last_summary_fingerprint=last_summary_fingerprint,
        )
    except Exception:
        if previous is None:
            registry.remove(config_id)
        else:
            registry.set(config_id, previous)
        raise
    if persist:
        try:
            _persist_configs()
        except Exception:
            await solaredge_service.remove(config_id)
            if previous is None:
                registry.remove(config_id)
            else:
                registry.set(config_id, previous)
                if previous_config is not None:
                    await solaredge_service.configure(previous_config, previous)
            raise HTTPException(status_code=500, detail={"error": "config_persistence_failed"})
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"site_configured": True},
    )


async def remove_config(config_id: str) -> bool:
    previous_session = solaredge_service._active.get(config_id)
    previous_config = previous_session.config if previous_session is not None else None
    await solaredge_service.remove(config_id)
    entry = registry.remove(config_id)
    if entry is None:
        return False
    try:
        _persist_configs()
    except Exception:
        registry.set(config_id, entry)
        if previous_config is not None:
            await solaredge_service.configure(previous_config, entry)
        raise HTTPException(status_code=500, detail={"error": "config_persistence_failed"})
    append_runtime_event(
        "runtime.config.removed",
        entry,
        {"site_configured": True},
    )
    return True


@automations.action(
    "refresh",
    label="Refresh SolarEdge power flow and energy totals",
    parameter_schema={},
    result_schema={"state": {"type": "object"}},
)
async def refresh_automation(
    request: AutomationActionRequest,
) -> AutomationActionResult:
    request_target = getattr(request, "target", None)
    target = request_target if isinstance(request_target, dict) else {}
    device_id = str(request.device_id or target.get("device_id") or "solaredge-site")
    config_id = str(request.config_id or target.get("config_id") or device_id)
    active_config_ids = getattr(solaredge_service, "active_config_ids", None)
    if active_config_ids is None:
        active = getattr(solaredge_service, "active_config_id", None)
        active_config_ids = [active] if active else []
    if not active_config_ids:
        return AutomationActionResult.failure(
            "SolarEdge is not configured", retryable=False
        )
    if config_id not in active_config_ids:
        return AutomationActionResult.failure(
            f"Automation target {config_id!r} is not the active SolarEdge config",
            retryable=False,
        )

    entry = registry.get(config_id) or {
        "device_id": device_id,
        "config_id": config_id,
    }
    append_runtime_event(
        "runtime.command.received",
        entry,
        {
            "command": request.command,
            "device_id": device_id,
            "entity_id": request.entity_id,
            "args": request.args,
            "target": target,
        },
    )
    try:
        state = await solaredge_service.refresh(config_id, force_summary=True)
    except (SolarEdgeRateLimitError, SolarEdgeTransientError) as exc:
        return AutomationActionResult.failure(
            str(exc), retryable=True, metadata={"service": "solaredge"}
        )
    except (SolarEdgeAuthenticationError, SolarEdgePermissionError, SolarEdgeRequestError) as exc:
        return AutomationActionResult.failure(
            str(exc), retryable=False, metadata={"service": "solaredge"}
        )
    except SolarEdgeClientError as exc:
        return AutomationActionResult.failure(
            str(exc), retryable=True, metadata={"service": "solaredge"}
        )

    return AutomationActionResult.success(
        state=state,
        command=request.command,
        device_id=device_id,
        config_id=config_id,
        target=target,
        params=request.args,
    )


assert_behaviors_contract(BEHAVIORS, automations)


async def _refresh_all_state() -> None:
    for config_id in solaredge_service.active_config_ids:
        await solaredge_service.refresh(config_id, force_summary=True)


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
