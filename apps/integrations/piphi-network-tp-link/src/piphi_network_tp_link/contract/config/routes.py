import asyncio
import math
import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from piphi_runtime_kit_python import (
    ConfigSyncCoordinator,
    EventClient,
    RuntimeConfigApplyResponse,
    RuntimeConfigRemoveResponse,
    TelemetryClient,
    build_config_apply_response,
    build_config_remove_response,
    create_tracked_task,
    format_config_apply_log,
    format_runtime_auth_sync_log,
    resolve_core_base_url,
    schedule_event_delivery,
    schedule_telemetry_delivery,
    shutdown_background_tasks as shutdown_runtime_background_tasks,
)
from piphi_runtime_kit_python.fastapi import (
    get_payload_container_id,
    sync_runtime_auth_from_fastapi_payload,
)

from piphi_network_tp_link.lib.kasa_client import execute_device_command, fetch_device_state
from piphi_network_tp_link.lib.logging import logger
from piphi_network_tp_link.lib.security import certified_profile, redact, resolve_local_host
from piphi_network_tp_link.lib.schemas import (
    DeconfigureConfig,
    RuntimeConfigSnapshot,
    RuntimeConfigSyncResponse,
    TPLinkDeviceConfig,
)
from piphi_network_tp_link.lib.store import (
    append_event,
    get_runtime_context,
    registry,
    update_device_state,
)

config_router = APIRouter(tags=["config"])

CORE_BASE_URL = resolve_core_base_url("http://127.0.0.1:31419")
POLL_INTERVAL_SECONDS = 30
MAX_CONSECUTIVE_FAILURES = 3
TELEMETRY_REQUEST_TIMEOUT_SECONDS = 3.0
EVENT_REQUEST_TIMEOUT_SECONDS = 3.0
runtime_context = get_runtime_context()
telemetry_client = TelemetryClient(
    process_state=runtime_context.process_state,
    core_base_url=CORE_BASE_URL,
    timeout_seconds=TELEMETRY_REQUEST_TIMEOUT_SECONDS,
)
event_client = EventClient(
    process_state=runtime_context.process_state,
    core_base_url=CORE_BASE_URL,
    timeout_seconds=EVENT_REQUEST_TIMEOUT_SECONDS,
)
config_sync = ConfigSyncCoordinator(process_state=runtime_context.process_state)


def _entry_id_for_config(payload: TPLinkDeviceConfig) -> str:
    return str(payload.config_id or payload.id).strip()


def _physical_device_id_for_config(payload: TPLinkDeviceConfig, entry_id: str) -> str:
    for value in (
        getattr(payload, "physical_device_id", None),
        payload.id,
        getattr(payload, "device_id", None),
    ):
        candidate = str(value or "").strip()
        if candidate and candidate != entry_id:
            return candidate
    return entry_id


def _normalize_snapshot_config(config: TPLinkDeviceConfig) -> TPLinkDeviceConfig:
    entry_id = _entry_id_for_config(config)
    if not entry_id or str(config.id or "").strip() == entry_id:
        return config
    return config.model_copy(
        update={
            "id": entry_id,
            "physical_device_id": _physical_device_id_for_config(config, entry_id),
        }
    )


def schedule_event_send(
    *,
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
    source: str = "tp_link_kasa_runtime",
    severity: str = "info",
) -> None:
    schedule_event_delivery(
        process_state=runtime_context.process_state,
        event_client=event_client,
        auth_context=runtime_context.auth,
        event_type=event_type,
        device=device,
        payload=payload,
        source=source,
        severity=severity,
        record_event=append_event,
        on_skipped=lambda reason, details: logger.debug(
            "event_send_skipped "
            f"reason={reason} "
            f"event_type={details.get('event_type') or event_type} "
            f"device_id={details.get('device_id') or 'unknown'}"
        ),
        on_error=lambda exc, details: logger.exception(
            "event_send_unexpected_error "
            f"event_type={details.get('event_type') or event_type} "
            f"device_id={details.get('device_id') or 'unknown'} "
            f"error={exc}"
        ),
    )


async def shutdown_background_tasks() -> None:
    await shutdown_runtime_background_tasks(runtime_context.process_state)


def _sync_runtime_auth_from_request(request: Request, payload: Any | None = None) -> None:
    parsed_headers = sync_runtime_auth_from_fastapi_payload(
        runtime_context,
        request,
        payload,
    )

    logger.info(
        format_runtime_auth_sync_log(
            parsed_headers,
            payload_container_id=get_payload_container_id(payload),
        )
    )


def _safe_float(value: Any) -> float | None:
    try:
        if value is None or isinstance(value, bool):
            return None
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _build_telemetry_metrics(telemetry_data: dict[str, Any]) -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "device_type": telemetry_data.get("device_type"),
        "model": telemetry_data.get("model"),
        "signal_strength": telemetry_data.get("signal_strength"),
    }
    if isinstance(telemetry_data.get("is_on"), bool):
        metrics["switch"] = metrics["is_on"] = telemetry_data["is_on"]

    current_power_w = _safe_float(telemetry_data.get("current_power_w"))
    today_kwh = _safe_float(telemetry_data.get("today_kwh"))
    month_kwh = _safe_float(telemetry_data.get("month_kwh"))

    energy = telemetry_data.get("energy") or {}
    features = telemetry_data.get("features") or {}
    if current_power_w is None:
        current_power_w = _safe_float(energy.get("current_power_w"))
    if today_kwh is None:
        today_kwh = _safe_float(energy.get("today_kwh"))
    if month_kwh is None:
        month_kwh = _safe_float(energy.get("month_kwh"))

    if current_power_w is not None:
        metrics["power"] = current_power_w
        metrics["energy_power"] = current_power_w
        metrics["current_power_w"] = current_power_w
    if today_kwh is not None:
        metrics["energy_today"] = today_kwh
        metrics["today_kwh"] = today_kwh
    if month_kwh is not None:
        metrics["energy_this_month"] = month_kwh
        metrics["month_kwh"] = month_kwh

    for capability, candidates in {
        "brightness": ("brightness", "dimming"),
        "color_temperature": ("color_temperature", "color_temp"),
        "temperature": ("temperature", "current_temperature", "ambient_temperature"),
        "humidity": ("humidity", "current_humidity", "relative_humidity"),
    }.items():
        for feature_id, feature in features.items():
            normalized_id = str(feature_id).strip().lower()
            if normalized_id not in candidates:
                continue
            value = _safe_float(
                feature.get("value") if isinstance(feature, dict) else None
            )
            if value is not None:
                metrics[capability] = value
                break

    return {key: value for key, value in metrics.items() if value is not None}


class _SupersededRead(HTTPException):
    def __init__(self) -> None:
        super().__init__(status_code=409, detail="Device read superseded")


_pending_reads: dict[str, object] = {}


def _mac(value: Any) -> str | None:
    text = str(value or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{2}([:-]?)(?:[0-9a-f]{2}\1){4}[0-9a-f]{2}", text):
        return text.replace(":", "").replace("-", "")
    return None


async def _read_observation(
    device_id: str,
    entry: dict[str, Any] | None,
    host: str,
    username: str | None,
    password: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    # A newer request supersedes both success and failure from an older one.
    ticket = object()
    _pending_reads[device_id] = ticket

    def check_current() -> None:
        if _pending_reads.get(device_id) is not ticket or registry.get(device_id) is not entry:
            raise _SupersededRead()

    try:
        payload = await fetch_device_state(host=host, username=username, password=password)
    except Exception:
        check_current()
        raise
    else:
        check_current()
    finally:
        if _pending_reads.get(device_id) is ticket:
            del _pending_reads[device_id]

    if not isinstance(payload, dict) or payload.get("error") or payload.get("error_code"):
        raise ValueError("Device returned no usable state")
    previous = (entry or {}).get("latest_state") or {}
    expected = _mac(previous.get("mac")) or _mac((entry or {}).get("physical_device_id"))
    observed = _mac(payload.get("mac"))
    if (expected and observed != expected) or (payload.get("mac") and not observed):
        raise ValueError("Device MAC missing or changed")
    if (not expected and previous.get("device_id")
            and payload.get("device_id") != previous["device_id"]):
        raise ValueError("Device identity missing or changed")

    payload = redact(payload)
    if not isinstance(payload.get("is_on"), bool):
        payload.pop("is_on", None)
    metrics = _build_telemetry_metrics(payload)
    if not metrics.keys() & {
        "is_on", "current_power_w", "today_kwh", "month_kwh",
        "brightness", "color_temperature", "temperature", "humidity",
    }:
        raise ValueError("Device returned no usable state")
    return payload, metrics


async def fetch_and_store_state(
    *,
    host: str,
    device_id: str,
    container_id: str | None,
    username: str | None = None,
    password: str | None = None,
) -> dict[str, Any]:
    device_entry = registry.get(device_id)
    if device_entry is None or device_entry.get("host", host) != host:
        raise _SupersededRead()
    try:
        payload, metrics = await _read_observation(device_id, device_entry, host, username, password)
    except (_SupersededRead, asyncio.CancelledError):
        raise
    except Exception:
        # Only the current observation can fail. Count it here for every reader.
        failures = device_entry.get("consecutive_failures", 0) + 1
        device_entry["consecutive_failures"] = failures
        if failures >= MAX_CONSECUTIVE_FAILURES and not device_entry.get("stale"):
            device_entry["stale"] = True
            schedule_event_send(
                event_type="device.stale",
                device=device_entry,
                payload={"device_id": device_id},
                severity="warning",
            )
        raise
    return _store_observation(device_id, device_entry, container_id, payload, metrics)


def _store_observation(
    device_id: str,
    device_entry: dict[str, Any],
    container_id: str | None,
    payload: dict[str, Any],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    previous_state = device_entry.get("latest_state") or {}
    stable_id = str(payload.get("mac") or payload.get("device_id") or "").strip()
    if stable_id:
        if not _mac(device_entry.get("physical_device_id")):
            device_entry["physical_device_id"] = stable_id
        device_entry["observed_model"] = payload.get("model")
    latest_state = update_device_state(device_id=device_id, state=payload)
    was_stale = device_entry.get("stale", False)
    device_entry["last_success_at"] = asyncio.get_running_loop().time()
    device_entry["consecutive_failures"] = 0
    device_entry["stale"] = False
    if was_stale:
        schedule_event_send(
            event_type="device.recovered",
            device=device_entry,
            payload={"device_id": device_id},
        )
    if container_id:
        schedule_telemetry_delivery(
            process_state=runtime_context.process_state,
            telemetry_client=telemetry_client,
            auth_context=runtime_context.auth,
            config_id=str(device_entry.get("config_id") or device_id),
            device_id=device_id,
            metrics=metrics,
            container_id=container_id,
            units={
                "brightness": "%",
                "color_temperature": "K",
                "power": "W",
                "energy_power": "W",
                "energy_today": "kWh",
                "energy_this_month": "kWh",
                "signal_strength": "dBm",
                "current_power_w": "W",
                "today_kwh": "kWh",
                "month_kwh": "kWh",
            },
            on_skipped=lambda reason, details: logger.warning(
                "telemetry_send_skipped "
                f"reason={reason} "
                f"device_id={details.get('device_id') or device_id}"
            ),
            on_error=lambda exc, details: logger.exception(
                "telemetry_send_unexpected_error "
                f"device_id={details.get('device_id') or device_id} "
                f"error={exc}"
            ),
        )
        previous_is_on = previous_state.get("is_on")
        current_is_on = payload.get("is_on")
        if (
            isinstance(previous_is_on, bool)
            and isinstance(current_is_on, bool)
            and previous_is_on != current_is_on
        ):
            schedule_event_send(
                event_type="device.turned_on" if current_is_on else "device.turned_off",
                device=device_entry,
                payload={"alias": device_entry.get("alias"), "is_on": current_is_on},
            )
    return latest_state


def start_device_poll_task(
    *,
    host: str,
    device_id: str,
    container_id: str | None,
    username: str | None = None,
    password: str | None = None,
) -> asyncio.Task[Any]:
    return create_tracked_task(
        poll_device_state(
            host=host,
            device_id=device_id,
            container_id=container_id,
            username=username,
            password=password,
        ),
        process_state=runtime_context.process_state,
    )


async def run_command_for_device(
    *,
    device_id: str,
    command: str,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    device = registry.get(device_id)
    if device is None:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' is not configured")

    read_only_commands = {"refresh", "read_energy"}
    if command not in read_only_commands:
        profile = certified_profile(device.get("certified_profile"), device.get("observed_model"))
        allowed = set(device.get("allowed_commands") or [])
        if not device.get("controls_enabled") or profile is None:
            raise HTTPException(status_code=403, detail="Device controls are not qualified and enabled")
        if command not in allowed or command not in set(profile["commands"]):
            raise HTTPException(status_code=403, detail="Command is not in the certified allow-list")

    try:
        if command in read_only_commands:
            result = await trigger_refresh(device_id)
            target = result["state"]
            child_id = str((args or {}).get("child_id") or "").strip()
            if child_id:
                target = next(
                    (child for child in target.get("children", []) if child.get("id") == child_id),
                    None,
                )
                if target is None:
                    raise ValueError("Unknown child device")
            if command == "read_energy" and not _build_telemetry_metrics(target).keys() & {
                "current_power_w", "today_kwh", "month_kwh",
            }:
                raise ValueError("No energy reading available")
        else:
            await execute_device_command(
                host=device["host"],
                command=command,
                args=args or {},
                username=device.get("username"),
                password=device.get("password"),
            )
            verified = await fetch_device_state(
                host=device["host"], username=device.get("username"), password=device.get("password")
            )
            if command == "turn_on" and verified.get("is_on") is not True:
                raise RuntimeError("post-write verification failed")
            if command == "turn_off" and verified.get("is_on") is not False:
                raise RuntimeError("post-write verification failed")
            result = verified
        schedule_event_send(
            event_type="device.command.executed",
            device=device,
            payload={
                "command": command,
                "args": redact(args or {}),
            },
        )
        return result
    except _SupersededRead:
        raise
    except Exception as exc:
        schedule_event_send(
            event_type="device.command.failed",
            device=device,
            payload={
                "command": command,
                "args": redact(args or {}),
                "error": type(exc).__name__,
            },
            severity="error",
        )
        raise HTTPException(status_code=400, detail="Command failed") from exc


async def trigger_refresh(device_id: str) -> dict[str, Any]:
    device = registry.get(device_id)
    if device is None:
        raise HTTPException(status_code=404, detail=f"Device '{device_id}' is not configured")

    try:
        return await fetch_and_store_state(
            host=device["host"],
            device_id=device_id,
            container_id=device.get("container_id"),
            username=device.get("username"),
            password=device.get("password"),
        )
    except _SupersededRead:
        raise
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Refresh failed: {exc}") from exc


async def poll_device_state(
    *,
    host: str,
    device_id: str,
    container_id: str | None,
    username: str | None = None,
    password: str | None = None,
) -> None:
    owner = registry.get(device_id)
    while owner is not None and registry.get(device_id) is owner:
        try:
            await fetch_and_store_state(
                host=host,
                device_id=device_id,
                container_id=container_id,
                username=username,
                password=password,
            )
            logger.info("state_poll_success device_id=%s", device_id)
        except asyncio.CancelledError:
            raise
        except _SupersededRead:
            if registry.get(device_id) is not owner:
                return
        except Exception as exc:
            logger.warning(
                "state_poll_error device_id=%s error=%s", device_id, type(exc).__name__
            )

        failures = owner.get("consecutive_failures", 0)
        await asyncio.sleep(min(POLL_INTERVAL_SECONDS * (2 ** min(failures, 3)), 300))


async def remove_device_config(device_id: str) -> bool:
    _pending_reads.pop(device_id, None)
    existing_poll = registry.remove(device_id)
    if existing_poll is not None:
        schedule_event_send(
            event_type="device.deconfigured",
            device=existing_poll,
            payload={
                "alias": existing_poll.get("alias"),
            },
        )
        task = existing_poll.get("task")
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    return existing_poll is not None


async def apply_device_config(payload: TPLinkDeviceConfig) -> dict[str, Any]:
    logger.info(format_config_apply_log(payload))
    resolved_container_id, _ = runtime_context.auth.resolve(container_id=payload.container_id)
    entry_id = _entry_id_for_config(payload)
    physical_device_id = _physical_device_id_for_config(payload, entry_id)

    resolve_local_host(payload.host)
    previous = registry.get(entry_id)
    username = payload.secret("username") or (previous or {}).get("username")
    password = payload.secret("password") or (previous or {}).get("password")
    initial_state, metrics = await _read_observation(
        entry_id, previous, payload.host, username, password,
    )
    if _mac(physical_device_id) and _mac(initial_state.get("mac")) != _mac(physical_device_id):
        raise ValueError("Configured MAC missing or changed")
    task = start_device_poll_task(
        host=payload.host,
        device_id=entry_id,
        container_id=resolved_container_id,
        username=username,
        password=password,
    )
    device_entry = registry.set(entry_id, {
        "task": task,
        "config_id": entry_id,
        "container_id": resolved_container_id,
        "device_id": entry_id,
        "physical_device_id": str(initial_state.get("mac") or physical_device_id),
        "host": payload.host,
        "alias": payload.alias,
        "integration_id": payload.integration_id,
        "username": username,
        "password": password,
        "controls_enabled": payload.controls_enabled,
        "certified_profile": payload.certified_profile,
        "allowed_commands": list(payload.allowed_commands),
        "observed_model": initial_state.get("model"),
    })
    _store_observation(entry_id, device_entry, resolved_container_id, initial_state, metrics)
    if previous and previous.get("task") and not previous["task"].done():
        previous["task"].cancel()

    schedule_event_send(
        event_type="device.configured",
        device=device_entry,
        payload={
            "alias": payload.alias,
            "physical_device_id": physical_device_id,
            "model": device_entry.get("latest_state", {}).get("model"),
        },
    )

    return build_config_apply_response(
        config_id=entry_id,
        container_id=resolved_container_id,
        metadata={"connected": True},
    ).model_dump()


async def apply_runtime_config_snapshot(payload: RuntimeConfigSnapshot) -> RuntimeConfigSyncResponse:
    normalized_payload = payload.model_copy(
        update={"configs": [_normalize_snapshot_config(config) for config in payload.configs]}
    )

    async def apply_config_with_context(config: TPLinkDeviceConfig) -> dict[str, Any]:
        effective_config = config.model_copy(
            update={
                "integration_id": config.integration_id or normalized_payload.integration_id,
                "container_id": config.container_id or normalized_payload.container_id,
            }
        )
        return await apply_device_config(effective_config)

    response = await config_sync.apply_snapshot(
        snapshot=normalized_payload,
        active_config_ids=registry.ids(),
        apply_config=apply_config_with_context,
        remove_config=remove_device_config,
        get_active_config_ids=registry.ids,
    )
    return RuntimeConfigSyncResponse(**response.model_dump())


@config_router.post("/config")
async def config(payload: TPLinkDeviceConfig, request: Request) -> RuntimeConfigApplyResponse:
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
async def deconfigure_device(payload: DeconfigureConfig) -> RuntimeConfigRemoveResponse:
    device_id = payload.config.get("id")
    if device_id is None:
        raise HTTPException(status_code=400, detail="Missing config id")

    removed = await remove_device_config(device_id)
    if not removed:
        logger.info(f"deconfigure_noop device_id={device_id}")

    return build_config_remove_response(
        config_id=str(device_id),
        removed=removed,
    )
