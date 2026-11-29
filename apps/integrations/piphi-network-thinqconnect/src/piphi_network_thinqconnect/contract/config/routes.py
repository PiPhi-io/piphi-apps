from __future__ import annotations

import asyncio
import math
import time
from copy import deepcopy
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    ConfigSyncCoordinator,
    RuntimeConfigApplyResponse,
    RuntimeConfigRemoveResponse,
    build_config_apply_response,
    build_config_remove_response,
    create_tracked_task,
    format_config_apply_log,
    format_runtime_auth_sync_log,
    schedule_event_delivery,
    schedule_telemetry_delivery,
)
from piphi_runtime_kit_python import (
    shutdown_background_tasks as shutdown_runtime_background_tasks,
)
from piphi_runtime_kit_python.fastapi import get_payload_container_id

from piphi_network_thinqconnect.lib.client import ThinQApiClient, ThinQClientError
from piphi_network_thinqconnect.lib.control_policy import (
    CERTIFIED_SIMULATOR_MAPPING,
    require_write_policy,
)
from piphi_network_thinqconnect.lib.logging import logger
from piphi_network_thinqconnect.lib.normalization import (
    normalize_device_snapshot,
    stable_account_id,
    stable_client_id,
)
from piphi_network_thinqconnect.lib.privacy import redact_sensitive
from piphi_network_thinqconnect.lib.push import (
    ThinQPushSupervisor,
    create_sdk_push_transport,
)
from piphi_network_thinqconnect.lib.runtime_auth import authorize_runtime_request
from piphi_network_thinqconnect.lib.schemas import (
    DeconfigureConfig,
    RuntimeConfigSnapshot,
    RuntimeConfigSyncResponse,
    ThinQDeviceConfig,
)
from piphi_network_thinqconnect.lib.simulator import SimulatedThinQClient
from piphi_network_thinqconnect.lib.store import (
    CORE_BASE_URL,
    INTEGRATION_ID,
    append_event,
    event_client,
    get_credential,
    get_runtime_context,
    registry,
    remove_credential,
    set_credential,
    telemetry_client,
    update_device_state,
)

config_router = APIRouter(tags=["config"])
POLL_INTERVAL_SECONDS = 60
TELEMETRY_REQUEST_TIMEOUT_SECONDS = 3.0
EVENT_REQUEST_TIMEOUT_SECONDS = 3.0
runtime_context = get_runtime_context()
thinq_client = ThinQApiClient()
simulator_client = SimulatedThinQClient()
telemetry_client.core_base_url = CORE_BASE_URL
telemetry_client.timeout_seconds = TELEMETRY_REQUEST_TIMEOUT_SECONDS
event_client.core_base_url = CORE_BASE_URL
event_client.timeout_seconds = EVENT_REQUEST_TIMEOUT_SECONDS
config_sync = ConfigSyncCoordinator(process_state=runtime_context.process_state)
push_supervisor: ThinQPushSupervisor | None = None
clock = time.monotonic


def _sync_runtime_auth_from_request(request: Request, payload: Any | None = None) -> None:
    parsed_headers = authorize_runtime_request(
        request,
        allow_bootstrap=True,
        payload_container_id=get_payload_container_id(payload),
    )
    logger.info(
        format_runtime_auth_sync_log(
            parsed_headers,
            payload_container_id=get_payload_container_id(payload),
        )
    )


def schedule_event_send(
    *,
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
    source: str = "lg_thinq_connect_runtime",
    severity: str = "info",
) -> None:
    schedule_event_delivery(
        process_state=runtime_context.process_state,
        event_client=event_client,
        auth_context=runtime_context.auth,
        event_type=event_type,
        device=redact_sensitive(device),
        payload=redact_sensitive(payload or {}, secrets=(str(device.get("access_token") or ""),)),
        source=source,
        severity=severity,
        record_event=append_event,
        on_skipped=lambda reason, details: logger.debug(
            "event_send_skipped reason=%s event_type=%s device_id=%s",
            reason,
            details.get("event_type") or event_type,
            details.get("device_id") or "unknown",
        ),
        on_error=lambda exc, details: logger.exception(
            "event_send_unexpected_error event_type=%s device_id=%s error_type=%s",
            details.get("event_type") or event_type,
            details.get("device_id") or "unknown",
            type(exc).__name__,
        ),
    )


async def shutdown_background_tasks() -> None:
    if push_supervisor is not None:
        await push_supervisor.shutdown()
    await shutdown_runtime_background_tasks(runtime_context.process_state)


def _poll_interval(entry: dict[str, Any]) -> int:
    value = entry.get("poll_interval_seconds")
    if isinstance(value, int):
        return max(15, value)
    return POLL_INTERVAL_SECONDS


def resolve_entry_id(device_or_config_id: str) -> str | None:
    if registry.get(device_or_config_id) is not None:
        return device_or_config_id
    for entry_id in registry.ids():
        entry = registry.get(entry_id) or {}
        if str(entry.get("device_id") or "") == str(device_or_config_id):
            return entry_id
    return None


def _build_telemetry_metrics(normalized_state: dict[str, Any]) -> dict[str, Any]:
    metrics = normalized_state.get("metrics")
    if not isinstance(metrics, dict):
        return {}
    result = dict(metrics)
    aliases = {
        "temperature": "current_temperature_c",
        "target_temperature": "target_temperature_c",
        "fan_speed": "wind_strength",
        "battery": "battery_percent",
        "filter_life": "filter_remain_percent",
        "power": "power_w",
        "brightness": "display_light",
    }
    for capability_id, metric_id in aliases.items():
        if metric_id in metrics:
            result[capability_id] = metrics[metric_id]
    if "filter_life" not in result:
        filter_values = [
            value for key, value in metrics.items()
            if key.endswith("_filter_remain_percent")
        ]
        if filter_values:
            result["filter_life"] = min(filter_values)
    summary = normalized_state.get("summary")
    if isinstance(summary, dict):
        if summary.get("mode") is not None:
            result["mode"] = summary["mode"]
        if summary.get("is_on") is not None:
            result["switch"] = summary["is_on"]
    return result


def _build_telemetry_units(normalized_state: dict[str, Any]) -> dict[str, Any]:
    units = normalized_state.get("units")
    if not isinstance(units, dict):
        return {}
    result = dict(units)
    aliases = {
        "temperature": "current_temperature_c",
        "target_temperature": "target_temperature_c",
        "battery": "battery_percent",
        "filter_life": "filter_remain_percent",
        "power": "power_w",
    }
    for capability_id, metric_id in aliases.items():
        if metric_id in units:
            result[capability_id] = units[metric_id]
    result.setdefault("fan_speed", "level")
    return result


def _classified_http_error(
    exc: ThinQClientError,
    *,
    config_id: str | None = None,
    existing_config_preserved: bool = False,
) -> HTTPException:
    statuses = {
        "invalid_pat": 401,
        "authorization_required": 403,
        "invalid_region": 422,
        "unsupported_device": 422,
        "rate_limited": 429,
        "transient_outage": 503,
    }
    actions = {
        "invalid_pat": "replace_pat",
        "authorization_required": "reauthorize_thinq_account",
        "invalid_region": "correct_country_code",
        "unsupported_device": "select_supported_device",
        "rate_limited": "retry_after_backoff",
        "transient_outage": "retry",
    }
    messages = {
        "invalid_pat": "The ThinQ personal access token is invalid or expired.",
        "authorization_required": "ThinQ account authorization does not permit this request.",
        "invalid_region": "The selected country or region is not eligible for this ThinQ account.",
        "unsupported_device": "The selected ThinQ device is unavailable or unsupported.",
        "rate_limited": "ThinQ is rate limiting requests; retry after backoff.",
        "transient_outage": "ThinQ is temporarily unavailable; retry without saving this configuration.",
    }
    reauth_required = exc.category in {"invalid_pat", "authorization_required"}
    detail: dict[str, Any] = {
        "code": exc.category,
        "message": messages.get(exc.category, "ThinQ is temporarily unavailable."),
        "action": actions.get(exc.category, "retry"),
        "retryable": exc.retryable,
        "reauth_required": reauth_required,
        "existing_config_preserved": existing_config_preserved,
    }
    if reauth_required and config_id:
        detail["credential_replacement"] = {
            "endpoint": "/config",
            "config_id": config_id,
            "field": "access_token",
            "preserves_identity": True,
        }
    return HTTPException(status_code=statuses.get(exc.category, 503), detail=detail)


async def _fetch_normalized_state(device: dict[str, Any]) -> dict[str, Any]:
    upstream_client = simulator_client if device.get("simulation_mode") else thinq_client
    access_token = str(device.get("access_token") or get_credential(str(device.get("id") or "")))
    snapshot = await upstream_client.fetch_device_snapshot(
        access_token=access_token,
        country_code=device["country_code"],
        device_id=device["device_id"],
        device_type=device["device_type"],
        client_id=device.get("client_id"),
    )
    normalized_state = normalize_device_snapshot(
        raw_device=snapshot["device"],
        raw_status=snapshot.get("status"),
        raw_profile=snapshot.get("profile"),
        raw_available_controls=snapshot.get("available_controls"),
    )
    normalized_state["client_id"] = snapshot.get("client_id") or device.get("client_id")
    return normalized_state


def _store_normalized_state(
    *,
    entry_id: str,
    device: dict[str, Any],
    normalized_state: dict[str, Any],
) -> dict[str, Any]:
    device["client_id"] = normalized_state.get("client_id")
    normalized_state["freshness"] = {
        "stale": False,
        "last_good_monotonic": clock(),
        "last_error": None,
    }
    if device.get("simulation_mode"):
        normalized_state["control_mapping_certification"] = CERTIFIED_SIMULATOR_MAPPING
    device["lifecycle"] = {"status": "ready", "reauth_required": False}
    latest_state = update_device_state(device_id=entry_id, state=normalized_state)
    resolved_container_id = device.get("container_id")
    if resolved_container_id:
        schedule_telemetry_delivery(
            process_state=runtime_context.process_state,
            telemetry_client=telemetry_client,
            auth_context=runtime_context.auth,
            config_id=str(device.get("config_id") or entry_id),
            device_id=str(device.get("device_id") or entry_id),
            metrics=_build_telemetry_metrics(normalized_state),
            container_id=resolved_container_id,
            units=_build_telemetry_units(normalized_state),
            on_skipped=lambda reason, details: logger.warning(
                "telemetry_send_skipped reason=%s device_id=%s",
                reason,
                details.get("device_id") or str(device.get("device_id") or entry_id),
            ),
            on_error=lambda exc, details: logger.exception(
                "telemetry_send_unexpected_error device_id=%s error_type=%s",
                details.get("device_id") or str(device.get("device_id") or entry_id),
                type(exc).__name__,
            ),
        )
    return latest_state


async def fetch_and_store_state(*, device_id: str) -> dict[str, Any]:
    entry_id = resolve_entry_id(device_id)
    if entry_id is None:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' is not configured")

    device = registry.get(entry_id)
    if device is None:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' is not configured")

    try:
        normalized_state = await _fetch_normalized_state(device)
    except ThinQClientError as exc:
        device["lifecycle"] = {
            "status": "reauth_required" if exc.category in {"invalid_pat", "authorization_required"} else "unavailable",
            "reason": exc.category,
            "retryable": exc.retryable,
        }
        last_good = device.get("latest_state")
        if isinstance(last_good, dict):
            freshness = last_good.setdefault("freshness", {})
            freshness.update(
                {
                    "stale": True,
                    "last_error": exc.category,
                    "last_failure_monotonic": clock(),
                }
            )
        if exc.category == "rate_limited":
            failures = int(device.get("quota_failures") or 0) + 1
            device["quota_failures"] = failures
            device["retry_not_before"] = clock() + min(900, 30 * (2 ** (failures - 1)))
        raise _classified_http_error(exc, config_id=str(device.get("config_id") or entry_id)) from exc

    device.pop("quota_failures", None)
    device.pop("retry_not_before", None)
    return _store_normalized_state(
        entry_id=entry_id,
        device=device,
        normalized_state=normalized_state,
    )


async def poll_device_state(*, device_id: str) -> None:
    while True:
        entry_id = resolve_entry_id(device_id)
        if entry_id is None:
            return
        entry = registry.get(entry_id)
        if entry is None:
            return

        retry_not_before = float(entry.get("retry_not_before") or 0)
        if retry_not_before > clock():
            await asyncio.sleep(min(_poll_interval(entry), retry_not_before - clock()))
            continue

        try:
            await fetch_and_store_state(device_id=entry_id)
            logger.info("state_poll_success device_id=%s", device_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep polling other devices
            logger.warning(
                "state_poll_error device_id=%s error_type=%s",
                device_id,
                type(exc).__name__,
            )

        await asyncio.sleep(_poll_interval(entry))


def start_device_poll_task(*, device_id: str) -> asyncio.Task[Any]:
    return create_tracked_task(
        poll_device_state(device_id=device_id),
        process_state=runtime_context.process_state,
    )


async def _cancel_poll_task(task: asyncio.Task[Any]) -> None:
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


async def trigger_refresh(device_id: str) -> dict[str, Any]:
    return await fetch_and_store_state(device_id=device_id)


def _emit_push_event(
    entry_id: str,
    event_type: str,
    payload: dict[str, Any],
    severity: str,
) -> None:
    device = registry.get(entry_id)
    if device is None:
        return
    schedule_event_send(
        event_type=event_type,
        device=device,
        payload=payload,
        source="lg_thinq_connect_push",
        severity=severity,
    )


def get_push_supervisor() -> ThinQPushSupervisor:
    global push_supervisor
    if push_supervisor is None:
        push_supervisor = ThinQPushSupervisor(
            transport_factory=create_sdk_push_transport,
            refresh=trigger_refresh,
            emit_event=_emit_push_event,
        )
    return push_supervisor


def _command_args_schema(latest_state: dict[str, Any], command: str) -> dict[str, Any]:
    available_commands = latest_state.get("available_commands")
    if not isinstance(available_commands, list):
        return {}
    definition = next(
        (
            candidate
            for candidate in available_commands
            if isinstance(candidate, dict) and candidate.get("id") == command
        ),
        None,
    )
    if not isinstance(definition, dict):
        return {}
    schema = definition.get("args_schema")
    return schema if isinstance(schema, dict) else {}


def _validate_command_args(
    *,
    device_id: str,
    command: str,
    args: dict[str, Any],
    schema: dict[str, Any],
) -> None:
    if command == "set_target_temperature":
        temperature_spec = schema.get("temperature")
        valid_contract = (
            isinstance(temperature_spec, dict)
            and str(temperature_spec.get("type") or "").casefold()
            in {"number", "integer"}
            and temperature_spec.get("required") is True
        )
        minimum = temperature_spec.get("minimum") if isinstance(temperature_spec, dict) else None
        maximum = temperature_spec.get("maximum") if isinstance(temperature_spec, dict) else None
        valid_contract = bool(
            valid_contract
            and not isinstance(minimum, bool)
            and isinstance(minimum, (int, float))
            and not isinstance(maximum, bool)
            and isinstance(maximum, (int, float))
        )
        try:
            valid_contract = bool(
                valid_contract
                and math.isfinite(float(minimum))
                and math.isfinite(float(maximum))
                and float(minimum) <= float(maximum)
            )
        except (OverflowError, TypeError, ValueError):
            valid_contract = False
        if not valid_contract:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Command '{command}' on device '{device_id}' is unavailable "
                    "because its negotiated safety contract is invalid"
                ),
            )

    unknown = sorted(set(args) - set(schema))
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown argument(s) for '{command}': {', '.join(unknown)}",
        )

    missing = sorted(
        name
        for name, spec in schema.items()
        if isinstance(spec, dict) and spec.get("required") is True and name not in args
    )
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Missing required argument(s) for '{command}': {', '.join(missing)}",
        )

    for name, value in args.items():
        spec = schema.get(name)
        if not isinstance(spec, dict):
            continue
        options = spec.get("options")
        if isinstance(options, list) and options and value not in options:
            raise HTTPException(
                status_code=400,
                detail=f"Argument '{name}' for '{command}' must be one of {options}",
            )

        value_type = str(spec.get("type") or "").casefold()
        if value_type in {"number", "integer"}:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise HTTPException(
                    status_code=400,
                    detail=f"Argument '{name}' for '{command}' must be a {value_type}",
                )
            try:
                numeric_value = float(value)
            except (OverflowError, ValueError):
                raise HTTPException(
                    status_code=400,
                    detail=f"Argument '{name}' for '{command}' must be finite",
                ) from None
            if not math.isfinite(numeric_value):
                raise HTTPException(
                    status_code=400,
                    detail=f"Argument '{name}' for '{command}' must be finite",
                )
            if value_type == "integer" and not numeric_value.is_integer():
                raise HTTPException(
                    status_code=400,
                    detail=f"Argument '{name}' for '{command}' must be an integer",
                )
            minimum = spec.get("minimum")
            maximum = spec.get("maximum")
            if isinstance(minimum, (int, float)) and numeric_value < float(minimum):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Argument '{name}' for '{command}' on device '{device_id}' "
                        f"must be at least {minimum}"
                    ),
                )
            if isinstance(maximum, (int, float)) and numeric_value > float(maximum):
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Argument '{name}' for '{command}' on device '{device_id}' "
                        f"must be at most {maximum}"
                    ),
                )
        elif value_type == "boolean" and not isinstance(value, bool):
            raise HTTPException(
                status_code=400,
                detail=f"Argument '{name}' for '{command}' must be a boolean",
            )
        elif value_type == "string" and not isinstance(value, str):
            raise HTTPException(
                status_code=400,
                detail=f"Argument '{name}' for '{command}' must be a string",
            )


async def run_command_for_device(
    *,
    device_id: str,
    command: str,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entry_id = resolve_entry_id(device_id)
    if entry_id is None:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' is not configured")

    device = registry.get(entry_id)
    if device is None:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' is not configured")

    lifecycle = device.get("lifecycle") if isinstance(device.get("lifecycle"), dict) else {}
    if lifecycle.get("status") == "reauth_required":
        raise HTTPException(
            status_code=401,
            detail={
                "code": str(lifecycle.get("reason") or "authorization_required"),
                "message": "Replace the ThinQ PAT or reauthorize the account before sending commands.",
                "action": "replace_pat",
                "reauth_required": True,
                "credential_replacement": {
                    "endpoint": "/config",
                    "config_id": str(device.get("config_id") or entry_id),
                    "field": "access_token",
                    "preserves_identity": True,
                },
            },
        )

    latest_state = device.get("latest_state") if isinstance(device.get("latest_state"), dict) else {}
    command_map = latest_state.get("command_map") if isinstance(latest_state.get("command_map"), dict) else {}
    mapping = command_map.get(command)
    if command == "toggle" and mapping is None:
        summary = latest_state.get("summary") if isinstance(latest_state.get("summary"), dict) else {}
        is_on = bool(summary.get("is_on"))
        mapping = command_map.get("turn_off") if is_on else command_map.get("turn_on")
    if mapping is None:
        raise HTTPException(
            status_code=400,
            detail=f"Command '{command}' is not supported for device '{device_id}'",
        )

    control_method = str(mapping.get("control_method") or "").strip()
    if not control_method:
        raise HTTPException(status_code=400, detail=f"Command '{command}' is missing a control method mapping")

    base_params = mapping.get("control_params") if isinstance(mapping.get("control_params"), dict) else {}
    arg_map = mapping.get("arg_map") if isinstance(mapping.get("arg_map"), dict) else {}
    effective_params = dict(base_params)
    args = args or {}
    _validate_command_args(
        device_id=device_id,
        command=command,
        args=args,
        schema=_command_args_schema(latest_state, command),
    )
    require_write_policy(command=command, device=device, latest_state=latest_state)

    for user_key, value in args.items():
        target_key = str(arg_map.get(user_key) or user_key)
        effective_params[target_key] = value

    try:
        upstream_client = simulator_client if device.get("simulation_mode") else thinq_client
        result = await upstream_client.execute_device_command(
            access_token=get_credential(entry_id),
            country_code=device["country_code"],
            device_id=device["device_id"],
            device_type=device["device_type"],
            control_method=control_method,
            control_params=effective_params,
            control_resource=str(mapping.get("control_resource") or "") or None,
            client_id=device.get("client_id"),
        )
    except ThinQClientError as exc:
        device["lifecycle"] = {
            "status": "reauth_required" if exc.category in {"invalid_pat", "authorization_required"} else "unavailable",
            "reason": exc.category,
            "retryable": exc.retryable,
        }
        schedule_event_send(
            event_type="device.command.failed",
            device=device,
            payload={
                "command": command,
                "control_method": control_method,
                "args": args,
                "error_code": exc.category,
                "retryable": exc.retryable,
            },
            severity="error",
        )
        raise _classified_http_error(
            exc,
            config_id=str(device.get("config_id") or entry_id),
        ) from exc

    schedule_event_send(
        event_type="device.command.executed",
        device=device,
        payload={
            "command": command,
            "control_method": control_method,
            "args": args,
            "control_params": effective_params,
        },
    )
    return result


def _find_duplicate_identity(*, account_id: str, device_id: str, excluding: str) -> str | None:
    for entry_id in registry.ids():
        if entry_id == excluding:
            continue
        entry = registry.get(entry_id) or {}
        if (
            str(entry.get("account_id") or "") == account_id
            and str(entry.get("device_id") or "") == device_id
        ):
            return entry_id
    return None


async def remove_device_config(device_id: str, *, emit_event: bool = True) -> bool:
    entry_id = resolve_entry_id(device_id)
    if entry_id is None:
        return False

    existing_entry = registry.get(entry_id)
    if push_supervisor is not None:
        await push_supervisor.remove_device(entry_id)
    if existing_entry and existing_entry.get("task") and not existing_entry["task"].done():
        existing_entry["task"].cancel()
        try:
            await existing_entry["task"]
        except asyncio.CancelledError:
            pass

    removed = registry.get(entry_id) is not None
    if existing_entry is not None and emit_event:
        schedule_event_send(
            event_type="device.deconfigured",
            device=existing_entry,
            payload={
                "device_name": existing_entry.get("device_name"),
                "device_type": existing_entry.get("device_type"),
            },
        )
    registry.remove(entry_id)
    remove_credential(entry_id)
    return removed


async def apply_device_config(payload: ThinQDeviceConfig) -> dict[str, Any]:
    logger.info(format_config_apply_log(payload))
    resolved_container_id, _ = runtime_context.auth.resolve(container_id=payload.container_id)
    existing_entry = registry.get(payload.id)
    resolved_client_id = payload.client_id or (
        str(existing_entry.get("client_id"))
        if existing_entry and existing_entry.get("client_id")
        else stable_client_id(
        access_token=payload.access_token,
        country_code=payload.country_code,
        device_id=payload.device_id,
        )
    )
    resolved_account_id = (
        "thinq-account-simulator"
        if payload.simulation_mode
        else str(existing_entry.get("account_id"))
        if existing_entry and existing_entry.get("account_id")
        else stable_account_id(
            access_token=payload.access_token,
            country_code=payload.country_code,
        )
    )
    if payload.account_id and payload.account_id != resolved_account_id:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "account_selection_mismatch",
                "message": "The selected ThinQ account does not match this PAT and country.",
            },
        )
    duplicate = _find_duplicate_identity(
        account_id=resolved_account_id,
        device_id=payload.device_id,
        excluding=payload.id,
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "duplicate_account_device",
                "existing_config_id": duplicate,
            },
        )

    candidate = {
        "id": payload.id,
        "task": None,
        "config_id": payload.config_id or payload.id,
        "container_id": resolved_container_id,
        "device_id": payload.device_id,
        "device_name": None,
        "device_type": payload.device_type,
        "access_token": payload.access_token,
        "country_code": payload.country_code.upper(),
        "account_id": resolved_account_id,
        "client_id": resolved_client_id,
        "alias": None,
        "integration_id": payload.integration_id or INTEGRATION_ID,
        "simulation_mode": payload.simulation_mode,
        "poll_interval_seconds": payload.poll_interval_seconds or POLL_INTERVAL_SECONDS,
        "push_events_enabled": payload.push_events_enabled,
        "lifecycle": {"status": "validating", "reauth_required": False},
    }

    try:
        initial_state = await _fetch_normalized_state(candidate)
    except ThinQClientError as exc:
        raise _classified_http_error(
            exc,
            config_id=payload.config_id or payload.id,
            existing_config_preserved=existing_entry is not None,
        ) from exc

    candidate.pop("access_token", None)
    existing_credential = get_credential(payload.id)
    existing_task = existing_entry.get("task") if existing_entry else None
    existing_snapshot = deepcopy(registry.state_snapshots.get(payload.id))

    def restore_existing() -> None:
        if existing_entry is not None:
            registry.set(payload.id, existing_entry)
            set_credential(payload.id, existing_credential)
            if existing_snapshot is not None:
                registry.state_snapshots[payload.id] = existing_snapshot
            else:
                registry.state_snapshots.pop(payload.id, None)
        else:
            registry.remove(payload.id)
            remove_credential(payload.id)

    registry.set(payload.id, candidate)
    set_credential(payload.id, payload.access_token)
    _store_normalized_state(
        entry_id=payload.id,
        device=candidate,
        normalized_state=initial_state,
    )
    try:
        task = start_device_poll_task(device_id=payload.id)
    except Exception:
        restore_existing()
        raise
    device_entry = registry.get(payload.id)
    if device_entry is None:
        await _cancel_poll_task(task)
        restore_existing()
        raise RuntimeError("Configured ThinQ device disappeared before polling started")
    device_entry["task"] = task
    removed_old_push = False
    try:
        if existing_entry is not None and push_supervisor is not None:
            await push_supervisor.remove_device(payload.id)
            removed_old_push = True
        if payload.push_events_enabled and not payload.simulation_mode:
            await get_push_supervisor().add_device(
                {**device_entry, "access_token": get_credential(payload.id)}
            )
    except Exception:
        await _cancel_poll_task(task)
        restore_existing()
        if (
            removed_old_push
            and existing_entry is not None
            and existing_entry.get("push_events_enabled")
            and not existing_entry.get("simulation_mode")
        ):
            await get_push_supervisor().add_device(
                {**existing_entry, "access_token": existing_credential}
            )
        raise
    if existing_task is not None and existing_task is not task and not existing_task.done():
        await _cancel_poll_task(existing_task)

    device_entry = registry.get(payload.id) or {}
    schedule_event_send(
        event_type="device.configured",
        device=device_entry,
        payload={
            "device_name": payload.device_name,
            "device_type": payload.device_type,
            "account_id": resolved_account_id,
            "alias": payload.alias,
        },
    )

    return build_config_apply_response(
        config_id=payload.config_id or payload.id,
        container_id=resolved_container_id,
        metadata={
            "device_id": payload.device_id,
            "device_type": payload.device_type,
            "poll_interval_seconds": payload.poll_interval_seconds or POLL_INTERVAL_SECONDS,
            "push_events_enabled": payload.push_events_enabled,
            "identity_preserved": existing_entry is not None,
            "credential_update": "replace_in_place",
            "lifecycle_status": "ready",
            "account_id": resolved_account_id,
            "live_writes": "simulator_only_unverified",
        },
    ).model_dump()


async def apply_runtime_config_snapshot(payload: RuntimeConfigSnapshot) -> RuntimeConfigSyncResponse:
    async def apply_config_with_context(config: ThinQDeviceConfig) -> dict[str, Any]:
        effective_config = config.model_copy(
            update={
                "integration_id": config.integration_id or payload.integration_id,
                "container_id": config.container_id or payload.container_id,
            }
        )
        return await apply_device_config(effective_config)

    response = await config_sync.apply_snapshot(
        snapshot=payload,
        active_config_ids=registry.ids(),
        apply_config=apply_config_with_context,
        remove_config=remove_device_config,
        get_active_config_ids=registry.ids,
    )
    return RuntimeConfigSyncResponse(**response.model_dump())


@config_router.post("/config")
async def config(payload: ThinQDeviceConfig, request: Request) -> RuntimeConfigApplyResponse:
    _sync_runtime_auth_from_request(request, payload)
    return RuntimeConfigApplyResponse.model_validate(await apply_device_config(payload))


@config_router.post("/configs/sync", response_model=RuntimeConfigSyncResponse)
async def sync_configs(payload: RuntimeConfigSnapshot, request: Request) -> RuntimeConfigSyncResponse:
    _sync_runtime_auth_from_request(request, payload)
    return await apply_runtime_config_snapshot(payload)


@config_router.post("/config/sync", response_model=RuntimeConfigSyncResponse)
async def sync_config(payload: RuntimeConfigSnapshot, request: Request) -> RuntimeConfigSyncResponse:
    _sync_runtime_auth_from_request(request, payload)
    return await apply_runtime_config_snapshot(payload)


@config_router.post("/deconfigure")
async def deconfigure_device(
    payload: DeconfigureConfig,
    request: Request,
) -> RuntimeConfigRemoveResponse:
    authorize_runtime_request(request)
    device_id = payload.config.get("id")
    if device_id is None:
        raise HTTPException(status_code=400, detail="Missing config.id")

    removed = await remove_device_config(str(device_id))
    return build_config_remove_response(
        config_id=str(device_id),
        removed=removed,
        metadata={"remaining_configs": registry.ids()},
    )
