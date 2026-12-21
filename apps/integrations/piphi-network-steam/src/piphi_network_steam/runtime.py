from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from piphi_runtime_kit_python import (
    AutomationActionRequest,
    AutomationActionResult,
    AutomationRegistry,
    IntegrationCommandRequest,
    IntegrationDiscoveryRequest,
    IntegrationDiscoveryResponse,
    IntegrationEventListResponse,
    RuntimeConfig,
    RuntimeConfigApplyResponse,
    RuntimeConfigRemoveResponse,
    RuntimeConfigSnapshot,
    RuntimeConfigSyncResponse,
    RuntimeDiagnosticsResponse,
    RuntimeHealthResponse,
    RuntimeStateService,
    build_config_apply_response,
    build_config_remove_response,
    build_discovery_response,
    build_event_list_response,
    build_local_event_record,
    create_runtime_starter,
    create_tracked_task,
    resolve_core_base_url,
    schedule_event_delivery,
    schedule_telemetry_delivery,
    validate_typed_configs,
)
from piphi_runtime_kit_python.fastapi import dispatch_automation_action_from_fastapi
from pydantic import BaseModel, Field, SecretStr, field_validator

from .runtime_auth import bind_identity, check_snapshot, provider_owner, release_identity
from .steam_client import (
    SteamAPIError,
    SteamAuthenticationError,
    SteamCredentials,
    SteamRateLimitError,
    SteamSnapshot,
    SteamWebAPIClient,
)

INTEGRATION_ID = "piphi-network-steam"
INTEGRATION_NAME = "Steam"
INTEGRATION_VERSION = "0.2.1"
DEFAULT_POLL_INTERVAL_SECONDS = 300
logger = logging.getLogger(__name__)

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
    core_base_url=resolve_core_base_url("http://127.0.0.1:31419") or "http://127.0.0.1:31419",
)
runtime = starter.runtime
registry = starter.registry
telemetry_client = starter.telemetry_client
event_client = starter.event_client
config_sync = starter.config_sync
steam_client = SteamWebAPIClient(before_request=provider_owner)
router = APIRouter()
automation_registry = AutomationRegistry()


async def _refresh_all_state() -> None:
    for config_id in registry.ids():
        await _read_and_store(config_id)


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
poll_tasks: dict[str, asyncio.Task[Any]] = {}
poll_status: dict[str, dict[str, Any]] = {}
refresh_locks: dict[str, asyncio.Lock] = {}
PUBLIC_STATE_FIELDS = {
    "persona_state",
    "is_online",
    "is_in_game",
    "current_game_app_id",
    "current_game_name",
    "library_visible",
    "recent_games_visible",
    "owned_game_count",
    "recent_game_count",
    "total_playtime_minutes",
    "recent_playtime_minutes",
}


class SteamConfig(RuntimeConfig):
    steam_id: str
    web_api_key: SecretStr
    display_name: str | None = None
    poll_interval_seconds: int = Field(
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        ge=60,
        le=86400,
    )

    @field_validator("steam_id")
    @classmethod
    def validate_steam_id(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) != 17 or not normalized.isdigit():
            raise ValueError("steam_id must be a 17-digit SteamID64")
        return normalized


class DeconfigurePayload(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)


def set_steam_client(client: SteamWebAPIClient) -> None:
    global steam_client
    steam_client = client


def _config_id(config: SteamConfig) -> str:
    return str(getattr(config, "config_id", None) or config.id)


def _credentials_from_config(config: SteamConfig) -> SteamCredentials:
    return SteamCredentials(
        steam_id=config.steam_id,
        web_api_key=config.web_api_key.get_secret_value(),
    )


def _credentials_from_entry(entry: dict[str, Any]) -> SteamCredentials:
    secret = entry["web_api_key"]
    return SteamCredentials(
        steam_id=str(entry["steam_id"]),
        web_api_key=(secret.get_secret_value() if isinstance(secret, SecretStr) else str(secret)),
    )


def _public_device(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "config_id": entry["config_id"],
        "device_id": entry["steam_id"],
        "integration_id": INTEGRATION_ID,
        "name": entry.get("display_name") or f"Steam {entry['steam_id']}",
    }


def _minimized_state(snapshot: SteamSnapshot) -> dict[str, Any]:
    return {key: value for key, value in snapshot.state.items() if key in PUBLIC_STATE_FIELDS}


def _raise_http_for_steam_error(exc: SteamAPIError) -> None:
    if isinstance(exc, SteamAuthenticationError):
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    if isinstance(exc, SteamRateLimitError):
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    raise HTTPException(status_code=502, detail=str(exc)) from exc


def _schedule_event(
    *,
    event_type: str,
    entry: dict[str, Any],
    payload: dict[str, Any] | None = None,
    severity: str = "info",
) -> None:
    device = _public_device(entry)
    registry.append_event(
        build_local_event_record(
            event_type=event_type,
            device=device,
            payload=payload,
            source=INTEGRATION_ID,
            severity=severity,
        )
    )
    schedule_event_delivery(
        process_state=runtime.process_state,
        event_client=event_client,
        auth_context=runtime.auth,
        event_type=event_type,
        device=device,
        payload=payload,
        source=INTEGRATION_ID,
        severity=severity,
    )


def _transition_events(
    entry: dict[str, Any],
    previous: dict[str, Any] | None,
    current: dict[str, Any],
) -> None:
    if previous is None:
        return
    before_game = previous.get("current_game_name")
    after_game = current.get("current_game_name")
    if not before_game and after_game:
        _schedule_event(
            event_type="steam.game.started",
            entry=entry,
            payload={"game_name": after_game, "app_id": current.get("current_game_app_id")},
        )
    elif before_game and not after_game:
        _schedule_event(
            event_type="steam.game.stopped",
            entry=entry,
            payload={"game_name": before_game},
        )
    elif before_game and after_game and before_game != after_game:
        _schedule_event(
            event_type="steam.game.changed",
            entry=entry,
            payload={"from": before_game, "to": after_game},
        )
    if previous.get("persona_state") != current.get("persona_state"):
        _schedule_event(
            event_type="steam.persona.changed",
            entry=entry,
            payload={
                "from": previous.get("persona_state"),
                "to": current.get("persona_state"),
            },
        )


async def _fetch_snapshot(credentials: SteamCredentials) -> SteamSnapshot:
    owner = provider_owner()
    try:
        snapshot = await steam_client.fetch_snapshot(credentials)
    except SteamAPIError:
        if provider_owner() != owner:
            raise HTTPException(503, "runtime identity changed")
        raise
    if provider_owner() != owner:
        raise HTTPException(503, "runtime identity changed")
    return snapshot


async def _read_and_store(config_id: str) -> SteamSnapshot:
    async with refresh_locks.setdefault(config_id, asyncio.Lock()):
        entry = registry.get(config_id)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
        if entry.get("container_id") != provider_owner():
            raise HTTPException(503, "runtime identity changed")
        poll_status.setdefault(config_id, {})["poll_in_progress"] = True
        previous = registry.state_snapshots.get(config_id, {}).get("state")
        try:
            snapshot = await _fetch_snapshot(_credentials_from_entry(entry))
        except SteamAPIError as exc:
            _record_failure(config_id, exc)
            raise
        state = {
            **_minimized_state(snapshot),
            "connected": True,
            "available": True,
            "stale": False,
            "reauth_required": False,
            "display_name": entry.get("display_name") or snapshot.state["persona_name"],
            "last_success_at": snapshot.sampled_at,
            "consecutive_failures": 0,
            "sampled_at": snapshot.sampled_at,
        }
        registry.update_state(config_id, state, device_id=entry["steam_id"])
        _transition_events(entry, previous, state)
        if entry.get("status") in {"unavailable", "reauth_required"}:
            _schedule_event(event_type="steam.account.recovered", entry=entry)
        entry["status"] = "available"
        schedule_telemetry_delivery(
            process_state=runtime.process_state,
            telemetry_client=telemetry_client,
            auth_context=runtime.auth,
            config_id=config_id,
            device_id=str(entry["steam_id"]),
            metrics={
                **snapshot.metrics,
                "available": True,
                "stale": False,
                "reauth_required": False,
                "consecutive_failures": 0,
            },
            container_id=entry.get("container_id"),
            timestamp=snapshot.sampled_at,
        )
        poll_status[config_id] = {
            "last_success_at": snapshot.sampled_at,
            "failure_reason": None,
            "consecutive_failures": 0,
            "poll_in_progress": False,
        }
        return snapshot


def _record_failure(config_id: str, exc: SteamAPIError | HTTPException) -> int:
    entry = registry.get(config_id)
    if entry is None:
        return 300
    old = registry.state_snapshots.get(config_id, {}).get("state", {})
    previous_status = str(entry.get("status") or "initializing")
    failures = int(entry.get("consecutive_failures") or 0) + 1
    entry["consecutive_failures"] = failures
    entry["status"] = "unavailable"
    reauth_required = isinstance(exc, SteamAuthenticationError)
    reason = (
        "authentication_required"
        if reauth_required
        else "rate_limited"
        if isinstance(exc, SteamRateLimitError)
        else "provider_unavailable"
    )
    retry_after = (
        exc.retry_after_seconds
        if isinstance(exc, SteamRateLimitError)
        else 3600
        if reauth_required
        else min(900, 60 * (2 ** min(failures - 1, 4)))
    )
    state = {
        **old,
        "connected": False,
        "available": False,
        "stale": bool(old.get("last_success_at")),
        "reauth_required": reauth_required,
        "failure_reason": reason,
        "consecutive_failures": failures,
    }
    registry.update_state(config_id, state, device_id=entry["steam_id"])
    poll_status[config_id] = {
        "last_success_at": old.get("last_success_at"),
        "failure_reason": reason,
        "consecutive_failures": failures,
        "retry_after_seconds": retry_after,
        "poll_in_progress": False,
    }
    if reauth_required:
        if previous_status != "reauth_required":
            _schedule_event(
                event_type="steam.account.reauth_required", entry=entry, severity="warning"
            )
        entry["status"] = "reauth_required"
    elif previous_status not in {"initializing", "unavailable", "reauth_required"}:
        _schedule_event(
            event_type="steam.account.unavailable",
            entry=entry,
            payload={"reason": reason},
            severity="warning",
        )
    return retry_after


async def _refresh_with_failure_state(config_id: str) -> SteamSnapshot:
    return await _read_and_store(config_id)


async def _poll_config(config_id: str, interval_seconds: int) -> None:
    delay = interval_seconds
    while True:
        try:
            await asyncio.sleep(delay)
            await _read_and_store(config_id)
            delay = interval_seconds
        except asyncio.CancelledError:
            raise
        except (SteamAPIError, HTTPException) as exc:
            del exc
            delay = int(poll_status.get(config_id, {}).get("retry_after_seconds") or 300)


def _validate_account_identity(config: SteamConfig) -> None:
    config_id = _config_id(config)
    current = registry.get(config_id)
    if current is not None and current["steam_id"] != config.steam_id:
        raise HTTPException(status_code=409, detail="Create a new configuration for another account")
    duplicate = next(
        (
            existing_id
            for existing_id, existing in registry.entries.items()
            if existing_id != config_id and str(existing.get("steam_id")) == config.steam_id
        ),
        None,
    )
    if duplicate:
        raise HTTPException(status_code=409, detail="Steam account is already configured")


async def apply_config(config: SteamConfig) -> dict[str, Any]:
    owner = provider_owner()
    if config.container_id is not None and config.container_id != owner:
        raise HTTPException(403, "runtime scope mismatch")
    bind_identity()
    config_id = _config_id(config)
    _validate_account_identity(config)
    try:
        initial = await _fetch_snapshot(_credentials_from_config(config))
    except SteamAPIError as exc:
        _raise_http_for_steam_error(exc)
    _validate_account_identity(config)
    await remove_config(config_id)
    entry: dict[str, Any] = {
        "config_id": config_id,
        "container_id": owner,
        "steam_id": config.steam_id,
        "device_id": config.steam_id,
        "web_api_key": SecretStr(config.web_api_key.get_secret_value()),
        "display_name": config.display_name or initial.state["persona_name"],
        "poll_interval_seconds": config.poll_interval_seconds,
        "status": "available",
        "consecutive_failures": 0,
    }
    registry.set(config_id, entry)
    state = {
        **_minimized_state(initial),
        "connected": True,
        "available": True,
        "stale": False,
        "reauth_required": False,
        "display_name": entry["display_name"],
        "last_success_at": initial.sampled_at,
        "consecutive_failures": 0,
        "sampled_at": initial.sampled_at,
    }
    registry.update_state(config_id, state, device_id=config.steam_id)
    schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry_client,
        auth_context=runtime.auth,
        config_id=config_id,
        device_id=config.steam_id,
        metrics=initial.metrics,
        container_id=entry.get("container_id"),
        timestamp=initial.sampled_at,
    )
    poll_status[config_id] = {
        "last_success_at": initial.sampled_at,
        "failure_reason": None,
        "consecutive_failures": 0,
        "poll_in_progress": False,
    }
    poll_tasks[config_id] = create_tracked_task(
        _poll_config(config_id, config.poll_interval_seconds),
        process_state=runtime.process_state,
    )
    _schedule_event(event_type="device.configured", entry=entry)
    return entry


async def remove_config(config_id: str) -> bool:
    task = poll_tasks.pop(config_id, None)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    entry = registry.remove(config_id)
    poll_status.pop(config_id, None)
    refresh_locks.pop(config_id, None)
    if entry is None:
        return False
    _schedule_event(event_type="device.deconfigured", entry=entry)
    return True


async def reset_runtime_state() -> None:
    # Shutdown is not a user deconfiguration: never enqueue outgoing events here.
    tasks = runtime.process_state.background_tasks.union(poll_tasks.values())
    for task in tasks:
        task.cancel()
    try:
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        poll_tasks.clear()
        poll_status.clear()
        refresh_locks.clear()
        registry.entries.clear()
        registry.state_snapshots.clear()
        registry.recent_events.clear()
        runtime.process_state.background_tasks.clear()
        runtime.process_state.current_generation = None
        runtime.auth.container_id = ""
        runtime.auth.internal_token = ""
        release_identity()


async def _refresh(action: AutomationActionRequest) -> AutomationActionResult:
    config_id = str(action.config_id or "").strip()
    try:
        snapshot = await _refresh_with_failure_state(config_id)
    except (SteamAPIError, HTTPException) as exc:
        status = exc.status_code if isinstance(exc, HTTPException) else 503
        return AutomationActionResult.failure(
            str(getattr(exc, "detail", exc)),
            retryable=status in {429, 502, 503},
            metadata={"status_code": status},
        )
    return AutomationActionResult.success(
        {"status": "ok", "config_id": config_id, "sampled_at": snapshot.sampled_at}
    )


automation_registry.action("refresh")(_refresh)


async def _extract_inputs(
    request: Request,
    payload: IntegrationDiscoveryRequest | None,
) -> dict[str, Any]:
    if payload is not None and isinstance(payload.inputs, dict) and payload.inputs:
        return dict(payload.inputs)
    try:
        raw = await request.json()
    except json.JSONDecodeError:
        return {}
    if not isinstance(raw, dict):
        return {}
    return dict(raw.get("inputs") or raw)


SENSOR_UNITS = {
    "connected": "boolean",
    "available": "boolean",
    "stale": "boolean",
    "reauth_required": "boolean",
    "last_success_at": "timestamp",
    "consecutive_failures": "count",
    "is_online": "boolean",
    "is_in_game": "boolean",
    "persona_state": "text",
    "current_game_name": "text",
    "owned_game_count": "games",
    "recent_game_count": "games",
    "total_playtime_minutes": "minutes",
    "recent_playtime_minutes": "minutes",
    "library_visible": "boolean",
    "recent_games_visible": "boolean",
}
CAPABILITIES = {
    **{key: {"kind": "sensor", "unit": unit} for key, unit in SENSOR_UNITS.items()},
    "refresh": {"kind": "action"},
}
COMMANDS: dict[str, dict[str, Any]] = {
    "refresh": {"description": "Fetch the latest Steam activity now.", "args_schema": {}},
}


def _entities() -> list[dict[str, Any]]:
    result = []
    for config_id, entry in registry.entries.items():
        state = registry.state_snapshots.get(config_id, {}).get("state", {})
        result.append(
            {
                "id": f"account:{config_id}",
                "name": entry.get("display_name") or f"Steam {entry['steam_id']}",
                "config_id": config_id,
                "device_id": entry["steam_id"],
                "device_class": "gaming_account",
                "entity_type": "account",
                "capabilities": [key for key in SENSOR_UNITS if key in state] + ["refresh"],
                "available_commands": [
                    {
                        "id": "refresh",
                        "label": "Refresh",
                        "kind": "action",
                        **COMMANDS["refresh"],
                    }
                ],
                "dashboard": {
                    "allowed_widgets": ["external-widget", "stat", "text"],
                    "default_widget": "external-widget",
                    "recommended_widgets": ["external-widget"],
                },
                "metadata": {"steam_id": entry["steam_id"]},
            }
        )
    return result


@router.get("/health")
async def health() -> RuntimeHealthResponse:
    return starter.health_response(
        metadata={"active_configs": len(registry.ids()), "poll_tasks": len(poll_tasks)}
    )


@router.get("/diagnostics")
async def diagnostics() -> RuntimeDiagnosticsResponse:
    return starter.diagnostics_response(
        diagnostics={
            "active_config_ids": registry.ids(),
            "poll_status": poll_status,
            "recent_event_count": len(registry.recent_events),
        }
    )


@router.get("/ui")
@router.get("/ui-config")
async def ui_config() -> dict[str, Any]:
    return {
        "schema": {
            "title": "Steam Setup",
            "description": "Connect one Steam account with its SteamID64 and Web API key.",
            "type": "object",
            "required": ["steam_id", "web_api_key"],
            "properties": {
                "steam_id": {
                    "type": "string",
                    "title": "SteamID64",
                    "pattern": "^[0-9]{17}$",
                },
                "web_api_key": {
                    "type": "string",
                    "title": "Steam Web API key",
                    "description": "Kept secret and used only for Steam Web API requests.",
                },
                "display_name": {"type": "string", "title": "Display name"},
                "poll_interval_seconds": {
                    "type": "integer",
                    "title": "Poll interval (seconds)",
                    "default": DEFAULT_POLL_INTERVAL_SECONDS,
                    "minimum": 60,
                },
            },
        },
        "uiSchema": {"web_api_key": {"ui:widget": "password"}},
    }


@router.get("/discover", response_model=IntegrationDiscoveryResponse)
@router.post("/discover", response_model=IntegrationDiscoveryResponse)
async def discover(
    request: Request,
    payload: IntegrationDiscoveryRequest | None = None,
) -> IntegrationDiscoveryResponse:
    inputs = await _extract_inputs(request, payload)
    try:
        config = SteamConfig(
            id="discovery",
            steam_id=str(inputs.get("steam_id") or ""),
            web_api_key=SecretStr(str(inputs.get("web_api_key") or "")),
        )
        snapshot = await _fetch_snapshot(_credentials_from_config(config))
    except SteamAPIError as exc:
        _raise_http_for_steam_error(exc)
    return build_discovery_response(
        [
            {
                "id": config.steam_id,
                "name": snapshot.state["persona_name"],
                "device_id": config.steam_id,
                "device_class": "gaming_account",
                "metadata": {
                    "library_visible": snapshot.state["library_visible"],
                },
            }
        ]
    )


@router.post("/config")
async def config(payload: SteamConfig) -> RuntimeConfigApplyResponse:
    entry = await apply_config(payload)
    return build_config_apply_response(
        config_id=_config_id(payload),
        container_id=entry.get("container_id"),
        metadata={"steam_id": entry["steam_id"]},
    )


async def apply_runtime_config_snapshot(
    payload: RuntimeConfigSnapshot,
) -> RuntimeConfigSyncResponse:
    check_snapshot(payload)
    raw_configs: list[Mapping[str, Any]] = [config.model_dump() for config in payload.configs]
    typed = payload.model_copy(update={"configs": validate_typed_configs(raw_configs, SteamConfig)})
    return await config_sync.apply_snapshot(
        snapshot=typed,
        active_config_ids=registry.ids(),
        apply_config=_apply_typed_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )


async def _apply_typed_config(config: RuntimeConfig) -> None:
    await apply_config(SteamConfig.model_validate(config.model_dump()))


@router.post("/configs/sync")
@router.post("/config/sync")
async def configs_sync(
    payload: RuntimeConfigSnapshot,
) -> RuntimeConfigSyncResponse:
    return await apply_runtime_config_snapshot(payload)


@router.post("/deconfigure")
async def deconfigure(
    payload: DeconfigurePayload,
) -> RuntimeConfigRemoveResponse:
    config_id = str(payload.config.get("config_id") or payload.config.get("id") or "")
    if not config_id:
        raise HTTPException(status_code=400, detail="config_id is required")
    return build_config_remove_response(
        config_id=config_id,
        removed=await remove_config(config_id),
    )


@router.get("/entities")
async def entities() -> dict[str, Any]:
    return starter.entities_response(
        entities=_entities(), capabilities=CAPABILITIES, commands=COMMANDS
    ).model_dump()


def _resolve_account(*sources: Mapping[str, Any]) -> str:
    selectors: dict[str, str] = {}
    for source in sources:
        for key in ("config_id", "device_id", "entity_id"):
            value = source.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                raise HTTPException(400, "Invalid account target")
            if selectors.setdefault(key, value.strip()) != value.strip():
                raise HTTPException(409, "Conflicting account targets")
    if not selectors:
        raise HTTPException(400, "config_id, entity_id, or device_id is required")
    matches = []
    for key, entry in registry.entries.items():
        identity = {"config_id": key, "device_id": entry["steam_id"], "entity_id": f"account:{key}"}
        if selectors.items() <= identity.items():
            matches.append(key)
    if len(matches) != 1:
        raise HTTPException(409 if matches else 404, "Expected one matching account")
    return matches[0]


@router.get("/state")
async def state(
    refresh: bool = Query(default=False),
    refresh_request_id: str | None = Query(default=None),
    device_id: str | None = None,
    config_id: str | None = None,
    entity_id: str | None = None,
) -> dict[str, Any]:
    service = starter.state
    selected = None
    if any(value is not None for value in (device_id, config_id, entity_id)):
        selected = _resolve_account(
            {"device_id": device_id, "config_id": config_id, "entity_id": entity_id}
        )

        async def read_account() -> None:
            await _read_and_store(selected)

        service = RuntimeStateService(registry)
        service.provide(read_account, source=INTEGRATION_ID)
    try:
        state_payload = await service.response(
            refresh=refresh,
            refresh_request_id=refresh_request_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state_payload["state"] = registry.state_snapshots
    if selected is not None:
        for field in ("entries", "state"):
            values = state_payload[field]
            state_payload[field] = {selected: values[selected]} if selected in values else {}
    return state_payload


@router.get("/events", response_model=IntegrationEventListResponse)
async def events() -> IntegrationEventListResponse:
    return build_event_list_response(registry.recent_events)


@router.post("/command")
async def command(payload: IntegrationCommandRequest, request: Request) -> dict[str, Any]:
    if payload.command != "refresh":
        raise HTTPException(status_code=400, detail=f"Unsupported command: {payload.command}")
    target = getattr(payload, "target", {})
    if not isinstance(target, dict):
        raise HTTPException(400, "Invalid account target")
    # Older clients put the configuration selector in args. Refresh has no other inputs.
    if payload.args.keys() - {"config_id"} or getattr(payload, "params", {}) != {}:
        raise HTTPException(400, "Refresh accepts no parameters")
    data = payload.model_dump(mode="python")
    config_id = _resolve_account(data, target, payload.args)
    result = await dispatch_automation_action_from_fastapi(
        automation_registry,
        request,
        {
            **data,
            "args": {},
            "config_id": config_id,
            "device_id": registry.entries[config_id]["steam_id"],
        },
    )
    if not result.ok:
        raise HTTPException(
            status_code=int(result.metadata.get("status_code") or 503),
            detail=result.error,
        )
    return result.model_dump(mode="json")
