from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    create_tracked_task,
    schedule_event_delivery,
    schedule_telemetry_delivery,
)

from .schemas import TuyaDeviceConfig
from .settings import (
    INTEGRATION_ID,
    INTEGRATION_NAME,
    INTEGRATION_VERSION,
    poll_error_event_cooldown_seconds,
    poll_failure_backoff_seconds,
    poll_jitter_seconds,
    max_concurrent_io,
    stale_after_seconds,
)
from .tuya import (
    TuyaClientError,
    close_device,
    execute_command,
    heartbeat_device,
    normalize_device_type,
    open_persistent_device,
    read_device_status,
)

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
event_client = starter.event_client
config_sync = starter.config_sync
poll_tasks: dict[str, asyncio.Task[Any]] = {}
logger = logging.getLogger(__name__)
_io_semaphore = asyncio.Semaphore(max_concurrent_io())


@dataclass(slots=True)
class TuyaDeviceSession:
    device: Any
    lock: asyncio.Lock


device_sessions: dict[str, TuyaDeviceSession] = {}
_SECRET_CONFIG_FIELDS = {
    "local_key",
    "localkey",
    "api_key",
    "apikey",
    "api_secret",
    "apisecret",
    "secret",
    "token",
    "password",
}
_EVENT_PRIVATE_FIELDS = _SECRET_CONFIG_FIELDS | {
    "config",
    "host",
    "alias",
    "tuya_device_id",
    "tuyadeviceid",
    "api_device_id",
    "apideviceid",
}

# Populated only after a model has a named real-hardware certification row and
# a reviewed, exact DP mapping. An empty registry intentionally makes
# consequential heuristic writes fail closed.
CERTIFIED_WRITE_MAPPINGS: dict[str, dict[str, Any]] = {}
_RAW_WRITE_COMMANDS = {"set_dp"}
_MUTATING_COMMANDS = {
    "turn_on",
    "turn_off",
    "set_brightness",
    "set_color_temp",
    "set_color_rgb",
    "set_fan_speed",
    "set_oscillate",
    "set_mode",
    "open_cover",
    "close_cover",
    "stop_cover",
    "set_cover_position",
    "set_temperature",
    "set_humidity",
}
_CERTIFICATION_REQUIRED_COMMANDS = {
    "plug": {"turn_on", "turn_off"},
    "switch": {"turn_on", "turn_off"},
    "light": {"turn_on", "turn_off", "set_brightness", "set_color_temp", "set_color_rgb", "set_mode"},
    "fan": {"turn_on", "turn_off", "set_fan_speed", "set_oscillate", "set_mode"},
    "cover": {"open_cover", "close_cover", "stop_cover", "set_cover_position"},
    "climate": {"turn_on", "turn_off", "set_temperature", "set_mode"},
    "humidifier": {"set_humidity", "set_mode"},
    "air_purifier": {"set_fan_speed", "set_mode"},
    "device": {"turn_on", "turn_off"},
}


def _persistence_path() -> str:
    return os.getenv("PIPHI_TUYA_STATE_PATH", "/var/lib/piphi/tuya-last-good.json")


def _identity_fingerprint(entry: dict[str, Any]) -> str:
    value = str(entry.get("tuya_device_id") or "")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _persist_last_good(entry: dict[str, Any], state: dict[str, Any]) -> None:
    """Persist only normalized, secret-free last-good state."""
    path = _persistence_path()
    if not path:
        return
    try:
        existing: dict[str, Any] = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                loaded = json.load(handle)
                if isinstance(loaded, dict):
                    existing = loaded
        existing[str(entry["config_id"])] = {
            "identity_fingerprint": _identity_fingerprint(entry),
            "state": redact_sensitive(state),
        }
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        temporary = f"{path}.tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(existing, handle, sort_keys=True)
        os.replace(temporary, path)
    except (OSError, ValueError, TypeError):
        logger.warning("Unable to persist normalized Tuya last-good state")


def _now() -> datetime:
    """Clock seam used by deterministic lifecycle tests."""
    return datetime.now(timezone.utc)


def _utc_now() -> str:
    return _now().isoformat()


def _runtime_status(entry: dict[str, Any]) -> dict[str, Any]:
    status = entry.get("runtime_status")
    if not isinstance(status, dict):
        status = {
            "consecutive_failures": 0,
            "last_refresh_at": None,
            "last_success_at": None,
            "last_failure_at": None,
            "last_error": None,
            "last_error_event_at": None,
            "last_latency_ms": None,
        }
        entry["runtime_status"] = status
    return status


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _secret_values(value: Any) -> set[str]:
    if not isinstance(value, dict):
        return set()
    secrets: set[str] = set()
    for key, item in value.items():
        if str(key).replace("-", "_").lower() in _SECRET_CONFIG_FIELDS and item:
            secrets.add(str(item))
        secrets.update(_secret_values(item))
    return secrets


def redact_sensitive(value: Any, *, secrets: set[str] | None = None) -> Any:
    """Recursively redact secret fields and known secret values."""
    known = set(secrets or set())
    known.update(_secret_values(value))
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            normalized = str(key).replace("-", "_").lower()
            result[key] = (
                "***redacted***"
                if normalized in _SECRET_CONFIG_FIELDS
                else redact_sensitive(item, secrets=known)
            )
        return result
    if isinstance(value, list):
        return [redact_sensitive(item, secrets=known) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive(item, secrets=known) for item in value)
    if isinstance(value, str):
        redacted = value
        for secret in sorted(known, key=len, reverse=True):
            if secret:
                redacted = redacted.replace(secret, "***redacted***")
        return redacted
    return copy.deepcopy(value)


def sanitize_entry(entry: dict[str, Any]) -> dict[str, Any]:
    public_fields = {
        "config_id",
        "device_id",
        "container_id",
        "integration_id",
        "device_type",
        "protocol_version",
        "poll_interval_seconds",
        "runtime_status",
        "latest_metrics",
        "latest_units",
    }
    return redact_sensitive(
        {key: value for key, value in entry.items() if key in public_fields}
    )


def _event_device(device: dict[str, Any]) -> dict[str, Any]:
    """Return only the stable routing identity required by Runtime Kit."""
    safe = {
        "device_id": str(device.get("device_id") or device.get("config_id") or ""),
        "config_id": str(device.get("config_id") or device.get("id") or ""),
        "integration_id": INTEGRATION_ID,
    }
    container_id = device.get("container_id")
    if container_id:
        safe["container_id"] = str(container_id)
    return safe


def _event_private_values(device: dict[str, Any]) -> set[str]:
    config = device.get("config") if isinstance(device.get("config"), dict) else {}
    values = _secret_values(config)
    for field in (
        "host",
        "alias",
        "tuya_device_id",
        "api_device_id",
        "api_key",
        "api_secret",
        "local_key",
    ):
        value = device.get(field) or config.get(field)
        if value:
            values.add(str(value))
    return values


def _sanitize_event_payload(value: Any, *, private_values: set[str]) -> Any:
    if isinstance(value, dict):
        return {
            key: _sanitize_event_payload(item, private_values=private_values)
            for key, item in value.items()
            if str(key).replace("-", "_").lower() not in _EVENT_PRIVATE_FIELDS
        }
    if isinstance(value, list):
        return [
            _sanitize_event_payload(item, private_values=private_values)
            for item in value
        ]
    if isinstance(value, str):
        sanitized = value
        for private_value in sorted(private_values, key=len, reverse=True):
            sanitized = sanitized.replace(private_value, "***redacted***")
        return sanitized
    return copy.deepcopy(value)


def certified_mapping_for(config: TuyaDeviceConfig) -> dict[str, Any] | None:
    mapping_id = str(config.certified_mapping_id or "").strip()
    mapping = CERTIFIED_WRITE_MAPPINGS.get(mapping_id)
    if not mapping or mapping.get("device_type") != normalize_device_type(
        config.device_type, alias=config.alias
    ):
        return None
    expected_config = mapping.get("config")
    if not isinstance(expected_config, dict):
        return None
    configured = config.model_dump()
    if any(configured.get(field) != value for field, value in expected_config.items()):
        return None
    return mapping


def ensure_command_allowed(config: TuyaDeviceConfig, command_name: str) -> None:
    if command_name in _RAW_WRITE_COMMANDS:
        raise TuyaClientError(
            "Raw Tuya DP writes are not exposed by this runtime; use a reviewed semantic command."
        )
    device_type = normalize_device_type(config.device_type, alias=config.alias)
    if command_name not in _MUTATING_COMMANDS:
        return
    mapping = certified_mapping_for(config)
    allowed = set(mapping.get("commands", [])) if mapping else set()
    if command_name not in allowed:
        raise TuyaClientError(
            f"Command '{command_name}' is disabled for uncertified {device_type} mappings. "
            "Select a registered certified_mapping_id validated on the exact hardware model."
        )


def make_entry(config: TuyaDeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    normalized_device_type = normalize_device_type(
        config.device_type, alias=config.alias
    )
    return {
        **identity,
        "host": config.host,
        "alias": config.alias or config.tuya_device_id,
        "tuya_device_id": config.tuya_device_id,
        "device_type": normalized_device_type,
        "protocol_version": config.version,
        "switch": config.switch,
        "poll_interval_seconds": config.poll_interval_seconds,
        # Preserve implicit family defaults across subsequent reads.
        "config": config.model_dump(
            exclude=None if "switch" in config.model_fields_set else {"switch"}
        ),
        "runtime_status": {
            "consecutive_failures": 0,
            "last_refresh_at": None,
            "last_success_at": None,
            "last_failure_at": None,
            "last_error": None,
            "last_error_event_at": None,
            "last_latency_ms": None,
        },
    }


def emit_runtime_event(
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
    *,
    severity: str = "info",
) -> dict[str, Any]:
    safe_payload = _sanitize_event_payload(
        payload or {}, private_values=_event_private_values(device)
    )
    safe_device = _event_device(device)
    event = build_local_event_record(
        event_type=event_type,
        device=safe_device,
        payload=safe_payload,
        source=INTEGRATION_ID,
        severity=severity,
    )
    registry.append_event(event)
    if runtime.auth.container_id and runtime.auth.internal_token:
        schedule_event_delivery(
            process_state=runtime.process_state,
            event_client=event_client,
            auth_context=runtime.auth,
            event_type=event_type,
            device=safe_device,
            payload=safe_payload,
            source=INTEGRATION_ID,
            severity=severity,
        )
    return event


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    return entry


def ensure_unique_device_identity(config: TuyaDeviceConfig) -> None:
    config_id = str(config.id)
    host = str(config.host).strip().lower()
    tuya_device_id = str(config.tuya_device_id).strip().lower()
    for existing in registry.entries.values():
        existing_config_id = str(existing.get("config_id") or existing.get("id") or "")
        if existing_config_id == config_id:
            continue
        existing_host = str(existing.get("host") or "").strip().lower()
        existing_device_id = str(existing.get("tuya_device_id") or "").strip().lower()
        if host and host == existing_host:
            raise TuyaClientError(
                f"This Tuya network endpoint is already configured as config_id={existing_config_id}"
            )
        if tuya_device_id and tuya_device_id == existing_device_id:
            raise TuyaClientError(
                f"This Tuya device identity is already configured as config_id={existing_config_id}"
            )


def find_entry(
    *, config_id: str | None = None, device_id: str | None = None
) -> dict[str, Any] | None:
    if config_id:
        entry = registry.get(config_id)
        if entry is not None:
            return entry
    if device_id:
        for entry in registry.entries.values():
            if str(entry.get("device_id")) == str(device_id):
                return entry
    return None


def _build_session_for_entry(entry: dict[str, Any]) -> TuyaDeviceSession:
    config = TuyaDeviceConfig.model_validate(entry["config"])
    return TuyaDeviceSession(device=open_persistent_device(config), lock=asyncio.Lock())


def get_device_session(entry: dict[str, Any]) -> TuyaDeviceSession:
    config_id = str(entry["config_id"])
    session = device_sessions.get(config_id)
    if session is None:
        session = _build_session_for_entry(entry)
        device_sessions[config_id] = session
    return session


def close_device_session(config_id: str) -> bool:
    session = device_sessions.pop(config_id, None)
    if session is None:
        return False
    try:
        close_device(session.device)
    except Exception:
        return False
    return True


async def _with_persistent_session(entry: dict[str, Any], operation):
    config_id = str(entry["config_id"])
    for attempt in range(2):
        if registry.get(config_id) is not entry:
            raise TuyaClientError("Tuya configuration changed during operation.")
        session = get_device_session(entry)
        async with session.lock, _io_semaphore:
            # A previous lock holder may have retired this session while we waited.
            if registry.get(config_id) is not entry:
                raise TuyaClientError("Tuya configuration changed during operation.")
            if device_sessions.get(config_id) is not session:
                continue
            try:
                result = await operation(session, attempt)
            except Exception:
                if registry.get(config_id) is entry and device_sessions.get(config_id) is session:
                    close_device_session(config_id)
                if attempt == 1:
                    raise
                continue
            if device_sessions.get(config_id) is not session or registry.get(config_id) is not entry:
                raise TuyaClientError("Tuya session changed during operation.")
            return result
    raise TuyaClientError("Tuya session unavailable after replacement.")


async def refresh_entry(entry: dict[str, Any]) -> dict[str, Any]:
    config = TuyaDeviceConfig.model_validate(entry["config"])
    status = _runtime_status(entry)
    try:

        async def _refresh(session: TuyaDeviceSession, attempt: int):
            if attempt > 0:
                await heartbeat_device(session.device)
            return await read_device_status(config, device=session.device)

        snapshot = await _with_persistent_session(entry, _refresh)
        now = _utc_now()
        status["consecutive_failures"] = 0
        status["last_refresh_at"] = now
        status["last_success_at"] = now
        status["last_error"] = None
        status["last_latency_ms"] = snapshot.metrics.get("latency_ms")
        status["availability"] = "available"
        state = {
            **snapshot.metrics,
            "device_type": entry["device_type"],
            "config_id": entry["config_id"],
            "last_refresh_at": status["last_refresh_at"],
            "last_success_at": status["last_success_at"],
            "consecutive_failures": status["consecutive_failures"],
            "availability": "available",
            "stale": False,
        }
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        entry["latest_metrics"] = snapshot.metrics
        entry["latest_units"] = snapshot.units
        _persist_last_good(entry, state)
        logger.info(
            "Tuya refresh succeeded for config_id=%s device_type=%s latency_ms=%s",
            entry["config_id"],
            entry["device_type"],
            snapshot.metrics.get("latency_ms"),
        )
        emit_runtime_event(
            "tuya.status.refreshed",
            entry,
            {
                "dp_count": snapshot.metrics.get("dp_count", 0),
                "persistent_session": True,
            },
        )
        return state
    except Exception as exc:
        if registry.get(entry["config_id"]) is not entry:
            # Never overwrite a replacement configuration's snapshot with our failure.
            raise TuyaClientError("Tuya configuration changed during refresh.") from exc
        reason = str(
            _sanitize_event_payload(
                str(exc), private_values=_event_private_values(entry)
            )
        )
        now = _utc_now()
        previous_error = str(status.get("last_error") or "")
        previous_error_event_at = status.get("last_error_event_at")
        status["consecutive_failures"] = (
            _safe_int(status.get("consecutive_failures")) + 1
        )
        status["last_refresh_at"] = now
        status["last_failure_at"] = now
        status["last_error"] = reason
        last_success = status.get("last_success_at")
        stale = bool(last_success)
        if stale and last_success:
            age = _now().timestamp() - datetime.fromisoformat(
                str(last_success)
            ).timestamp()
            stale = 0 <= age <= stale_after_seconds()
        last_good = (entry.get("latest_metrics") or {}) if stale else {}
        last_units = (entry.get("latest_units") or {}) if stale else {}
        config = TuyaDeviceConfig.model_validate(entry["config"])
        availability = "sleeping" if config.sleepy_device else ("stale" if stale else "unavailable")
        status["availability"] = availability
        state = {
            **last_good,
            "connected": False,
            "device_type": entry["device_type"],
            "config_id": entry["config_id"],
            "error": reason,
            "last_refresh_at": status["last_refresh_at"],
            "last_failure_at": status["last_failure_at"],
            "consecutive_failures": status["consecutive_failures"],
            "availability": availability,
            "stale": stale,
        }
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        entry["latest_metrics"] = {**last_good, "connected": False, "stale": stale}
        entry["latest_units"] = {**last_units, "connected": "bool", "stale": "bool"}
        logger.warning(
            "Tuya refresh failed for config_id=%s device_type=%s failures=%s error=%s",
            entry["config_id"],
            entry["device_type"],
            status["consecutive_failures"],
            reason,
        )
        should_emit_error = (
            reason != previous_error
            or not previous_error_event_at
            or (
                _now().timestamp()
                - datetime.fromisoformat(str(previous_error_event_at)).timestamp()
            )
            >= poll_error_event_cooldown_seconds()
        )
        if should_emit_error:
            status["last_error_event_at"] = now
            emit_runtime_event(
                "tuya.status.error",
                entry,
                {
                    "error": reason,
                    "consecutive_failures": status["consecutive_failures"],
                },
                severity="warning",
            )
        return state


def _schedule_latest_telemetry(entry: dict[str, Any]) -> None:
    latest_metrics = entry.get("latest_metrics") or {}
    latest_units = entry.get("latest_units") or {}
    if not latest_metrics:
        return
    if not (runtime.auth.container_id and runtime.auth.internal_token):
        return
    schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=runtime.auth,
        device_id=str(entry["device_id"]),
        container_id=entry.get("container_id"),
        config_id=entry.get("config_id"),
        metrics=latest_metrics,
        units=latest_units,
    )


def stop_poll_task(config_id: str) -> bool:
    task = poll_tasks.pop(config_id, None)
    if task is None:
        return False
    if not task.done():
        task.cancel()
    return True


def _effective_poll_interval(config: TuyaDeviceConfig) -> int:
    """Never apply the generic fast poll cadence to declared sleepy devices."""
    minimum = 300 if config.sleepy_device else 10
    return max(minimum, int(config.poll_interval_seconds))


async def _poll_entry_loop(config_id: str) -> None:
    try:
        while True:
            entry = registry.get(config_id)
            if entry is None:
                return
            config = TuyaDeviceConfig.model_validate(entry["config"])
            status = _runtime_status(entry)
            base_interval = _effective_poll_interval(config)
            failure_backoff = min(_safe_int(status.get("consecutive_failures")), 4) * (
                poll_failure_backoff_seconds()
            )
            jitter = random.uniform(0.0, poll_jitter_seconds())
            await asyncio.sleep(base_interval + failure_backoff + jitter)
            entry = registry.get(config_id)
            if entry is None:
                return
            if _is_live(await refresh_entry(entry)):
                _schedule_latest_telemetry(entry)
    except asyncio.CancelledError:
        raise


def start_poll_task(entry: dict[str, Any]) -> asyncio.Task[Any]:
    config_id = str(entry["config_id"])
    stop_poll_task(config_id)
    task = create_tracked_task(
        _poll_entry_loop(config_id),
        process_state=runtime.process_state,
    )
    poll_tasks[config_id] = task
    task.add_done_callback(lambda _task, cid=config_id: poll_tasks.pop(cid, None))
    return task


async def apply_config(config: TuyaDeviceConfig) -> None:
    config_id = str(config.id)
    ensure_unique_device_identity(config)

    # Validate a completely separate candidate session before touching the
    # working entry. This makes key rotation, reauth, address changes, and
    # reconfigure transactional.
    candidate_device = open_persistent_device(config)
    try:
        async with _io_semaphore:
            candidate_snapshot = await read_device_status(config, device=candidate_device)
    except Exception as exc:
        close_device(candidate_device)
        reason = str(
            _sanitize_event_payload(str(exc), private_values=_secret_values(config.model_dump()))
        )
        raise TuyaClientError(
            f"Config validation failed for configured Tuya device: {reason}"
        ) from exc

    entry = make_entry(config)
    stop_poll_task(config_id)
    close_device_session(config_id)
    registry.set(config_id, entry)
    device_sessions[config_id] = TuyaDeviceSession(
        device=candidate_device, lock=asyncio.Lock()
    )
    now = _utc_now()
    status = _runtime_status(entry)
    status.update(
        {
            "consecutive_failures": 0,
            "last_refresh_at": now,
            "last_success_at": now,
            "last_error": None,
            "last_latency_ms": candidate_snapshot.metrics.get("latency_ms"),
            "availability": "available",
        }
    )
    state = {
        **candidate_snapshot.metrics,
        "device_type": entry["device_type"],
        "config_id": config_id,
        "last_refresh_at": now,
        "last_success_at": now,
        "consecutive_failures": 0,
        "availability": "available",
        "stale": False,
    }
    registry.update_state(config_id, state, device_id=entry["device_id"])
    entry["latest_metrics"] = candidate_snapshot.metrics
    entry["latest_units"] = candidate_snapshot.units
    _persist_last_good(entry, state)
    emit_runtime_event(
        "tuya.status.refreshed",
        entry,
        {"dp_count": candidate_snapshot.metrics.get("dp_count", 0), "persistent_session": True},
    )

    _schedule_latest_telemetry(entry)
    logger.info(
        "Applied Tuya config_id=%s device_type=%s",
        config_id,
        entry["device_type"],
    )
    emit_runtime_event(
        "tuya.config.applied",
        entry,
        {
            "device_type": entry["device_type"],
            "poll_interval_seconds": entry["poll_interval_seconds"],
            "persistent_session": True,
        },
    )
    start_poll_task(entry)


async def remove_config(config_id: str) -> bool:
    stop_poll_task(config_id)
    close_device_session(config_id)
    entry = registry.remove(config_id)
    if entry is None:
        return False
    emit_runtime_event(
        "tuya.config.removed",
        entry,
        {"device_type": entry.get("device_type")},
    )
    return True


def _is_live(state: dict[str, Any]) -> bool:
    return (
        state.get("connected") is True
        and not state.get("stale")
        and state.get("availability", "available") == "available"
    )


async def execute_command_for_entry(
    entry: dict[str, Any],
    command_name: str,
    args: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if command_name == "refresh":
        state = await refresh_entry(entry)
        if not _is_live(state):
            raise TuyaClientError("Tuya refresh failed: live state unavailable.")
        emit_runtime_event(
            "tuya.command.executed",
            entry,
            {"command": command_name, "args": args or {}, "refreshed": True},
        )
        _schedule_latest_telemetry(entry)
        return {"result": {"command": command_name}, "state": state}

    config = TuyaDeviceConfig.model_validate(entry["config"])
    ensure_command_allowed(config, command_name)
    mapping = certified_mapping_for(config)
    before_state = copy.deepcopy(
        (registry.state_snapshots.get(str(entry["config_id"])) or {}).get("state", {})
    )

    async def _execute(session: TuyaDeviceSession, _attempt: int):
        return await execute_command(
            config, command_name, args or {}, device=session.device
        )

    await _with_persistent_session(entry, _execute)
    state = await refresh_entry(entry)
    if not _is_live(state):
        # A cached value proves neither success nor a mismatch warranting rollback.
        raise TuyaClientError("Post-write verification failed: live state unavailable.")
    verification = (
        mapping.get("verification", {}).get(command_name, {})
        if isinstance(mapping, dict)
        else {}
    )
    if verification:
        metric = str(verification.get("metric") or "")
        expected = verification.get("expected")
        argument = verification.get("argument")
        if argument:
            expected = (args or {}).get(str(argument))
        if not metric or state.get(metric) != expected:
            rollback = verification.get("rollback")
            if rollback:
                rollback_args = dict(verification.get("rollback_args") or {})
                if verification.get("rollback_from_metric"):
                    rollback_args[str(verification["rollback_from_argument"])] = (
                        before_state.get(str(verification["rollback_from_metric"]))
                    )

                async def _rollback(session: TuyaDeviceSession, _attempt: int):
                    return await execute_command(
                        config, str(rollback), rollback_args, device=session.device
                    )

                try:
                    await _with_persistent_session(entry, _rollback)
                    await refresh_entry(entry)
                except Exception:
                    logger.exception(
                        "Certified Tuya command rollback failed for config_id=%s command=%s",
                        entry["config_id"],
                        command_name,
                    )
            raise TuyaClientError(
                f"Post-write verification failed for certified command '{command_name}'"
            )
    logger.info(
        "Executed Tuya command config_id=%s command=%s",
        entry["config_id"],
        command_name,
    )
    emit_runtime_event(
        "tuya.command.executed",
        entry,
        {"command": command_name, "args": args or {}, "refreshed": True},
    )
    _schedule_latest_telemetry(entry)
    # Vendor DPS acknowledgements are deliberately not returned to callers.
    return {"result": {"acknowledged": True}, "state": state}


async def refresh_all_entries() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for entry in registry.entries.values():
        state = await refresh_entry(entry)
        results.append(state)
        if _is_live(state):
            _schedule_latest_telemetry(entry)
    # The runtime kit treats any normal return as a successful receipt.
    if not results or not all(_is_live(state) for state in results):
        raise TuyaClientError("Tuya refresh failed: live state unavailable.")
    return results


async def shutdown_runtime_resources() -> None:
    tasks = list(poll_tasks.values())
    for task in tasks:
        if not task.done():
            task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    poll_tasks.clear()
    for config_id in list(device_sessions.keys()):
        close_device_session(config_id)


__all__ = [
    "TuyaClientError",
    "apply_config",
    "close_device_session",
    "config_sync",
    "device_sessions",
    "ensure_unique_device_identity",
    "ensure_command_allowed",
    "event_client",
    "execute_command_for_entry",
    "find_entry",
    "get_device_session",
    "get_entry_or_404",
    "poll_tasks",
    "refresh_all_entries",
    "refresh_entry",
    "registry",
    "runtime",
    "redact_sensitive",
    "sanitize_entry",
    "shutdown_runtime_resources",
    "start_poll_task",
    "starter",
    "stop_poll_task",
    "telemetry",
]
starter.state.provide(refresh_all_entries, source=INTEGRATION_ID)
