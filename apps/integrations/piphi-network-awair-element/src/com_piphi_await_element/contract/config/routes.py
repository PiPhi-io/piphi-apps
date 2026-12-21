from __future__ import annotations

import asyncio
import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException
from piphi_runtime_kit_python import (
    ConfigSyncCoordinator,
    RuntimeConfigApplyResponse,
    RuntimeConfigRemoveResponse,
    TelemetryClient,
    build_config_apply_response,
    build_config_remove_response,
    resolve_core_base_url,
    schedule_telemetry_delivery,
)
from pydantic import BaseModel, ConfigDict, Field

from com_piphi_await_element.lib.awair_client import AwairLocalClient, AwairTransportError
from com_piphi_await_element.lib.logging import log_event
from com_piphi_await_element.lib.manifest import load_manifest
from com_piphi_await_element.lib.schemas import (
    AwairElement,
    DeconfigureConfig,
    RuntimeConfigSnapshot,
    RuntimeConfigSyncResponse,
)
from com_piphi_await_element.lib.scope import provisioned_integration, require_scope
from com_piphi_await_element.lib.store import append_event, get_runtime_context, registry

config_router = APIRouter(tags=["config"])
CORE_BASE_URL = resolve_core_base_url("http://127.0.0.1:31419")
UNITS = {
    "pm25": "ug/m3", "pm10_est": "ug/m3", "score": "%", "co2": "ppm",
    "co2_est": "ppm", "co2_est_baseline": "ppm", "voc": "ppb",
    "voc_baseline": "ppb", "voc_h2_raw": "raw", "voc_ethanol_raw": "raw",
    "humidity": "%", "absolute_humidity": "g/m3", "temperature": "°C",
    "dew_point": "°C",
}

runtime_context = get_runtime_context()
manifest = load_manifest()
telemetry_client = TelemetryClient(
    process_state=runtime_context.process_state,
    core_base_url=CORE_BASE_URL or "http://127.0.0.1:31419",
    timeout_seconds=4.0,
)
config_sync = ConfigSyncCoordinator(process_state=runtime_context.process_state)


@dataclass
class RuntimeData:
    configs: dict[str, AwairElement] = field(default_factory=dict)
    clients: dict[str, AwairLocalClient] = field(default_factory=dict)
    tasks: dict[str, asyncio.Task] = field(default_factory=dict)
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    config_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    connector: Any = AwairLocalClient.connect


runtime_data = RuntimeData()


def stable_device_id(identity: str) -> str:
    normalized = "".join(ch.lower() for ch in identity if ch.isalnum())
    if len(normalized) < 3:
        raise ValueError("device identity is invalid")
    digest = hashlib.sha256(f"awair-element:{normalized}".encode()).hexdigest()[:20]
    return f"awair-element:{digest}"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _record_event(event_type: str, entry: dict[str, Any]) -> None:
    append_event(
        {
            "event_type": event_type,
            "source": manifest["id"],
            "config_id": entry.get("config_id"),
            "device_id": entry.get("device_id"),
            "severity": "info",
            "timestamp": _now(),
            "payload": {},
        }
    )


def _schedule_state(
    entry: dict[str, Any], metrics: dict[str, Any], *, timestamp: str,
    units: dict[str, str] | None = None,
) -> None:
    if os.getenv("PIPHI_AWAIR_NATIVE_PULL_ONLY") == "true":
        return
    schedule_telemetry_delivery(
        process_state=runtime_context.process_state,
        telemetry_client=telemetry_client,
        auth_context=runtime_context.auth,
        config_id=str(entry["config_id"]),
        device_id=str(entry["device_id"]),
        container_id=entry.get("container_id"),
        metrics=metrics,
        timestamp=timestamp,
        units=units,
    )


MAX_SAMPLE_AGE = timedelta(minutes=5)
DEVICE_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-5][0-9])"
)


def observation_error(timestamp: Any, polled_at: str, previous: str | None = None) -> str:
    if not isinstance(timestamp, str) or not DEVICE_TIME.fullmatch(timestamp):
        return "invalid_timestamp"
    try:
        observed = datetime.fromisoformat(timestamp)
        age = datetime.fromisoformat(polled_at) - observed
    except ValueError:
        return "invalid_timestamp"
    if age < timedelta(0):
        return "future_timestamp"
    # A repeated observation can restore health, but never move device time backwards.
    if age > MAX_SAMPLE_AGE or (previous and observed < datetime.fromisoformat(previous)):
        return "stale_observation"
    return ""


def _publish(entry: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    was_unavailable = entry.get("availability") == "unavailable"
    # Poll health follows the runtime clock, even when the device repeats an
    # older sample. Core skips null metrics, so explicitly clear the last error.
    polled_at = _now()
    config_id = str(entry["config_id"])
    previous = registry.state_snapshots.get(config_id, {}).get("state", {})
    error = observation_error(metrics.get("timestamp"), polled_at, previous.get("timestamp"))
    health = {
        "available": True,
        "stale": bool(error),
        "last_success_at": polled_at,
        "consecutive_failures": 0,
        "error_category": error,
    }
    state = {**(previous if error else metrics), **health}
    entry.update(
        availability="online",
        last_success_at=state["last_success_at"],
        consecutive_failures=0,
        last_error_category=error or None,
    )
    registry.update_state(config_id, state, device_id=str(entry["device_id"]))
    # Native pull needs the device timestamp in the local snapshot.
    _schedule_state(entry, health, timestamp=polled_at)
    if not error:
        outbound = metrics.copy()
        observed_at = outbound.pop("timestamp")
        _schedule_state(entry, outbound, timestamp=observed_at, units=UNITS)
    if was_unavailable:
        _record_event("device.restored", entry)
    return state


def _mark_stale(entry: dict[str, Any], category: str) -> dict[str, Any]:
    config_id = str(entry["config_id"])
    failures = int(entry.get("consecutive_failures", 0)) + 1
    previous = registry.state_snapshots.get(config_id, {}).get("state", {})
    health = {
        "available": False,
        "stale": True,
        "error_category": category,
        "consecutive_failures": failures,
    }
    state = {**previous, **health}
    was_online = entry.get("availability") == "online"
    entry.update(
        availability="unavailable",
        consecutive_failures=failures,
        last_error_category=category,
    )
    registry.update_state(config_id, state, device_id=str(entry["device_id"]))
    # This failure is a new observation of health, not of the cached air readings.
    _schedule_state(entry, health, timestamp=_now())
    if was_online:
        _record_event("device.unavailable", entry)
    return state


async def _close(client: AwairLocalClient | None) -> None:
    if client is not None:
        try:
            await client.close()
        except (OSError, RuntimeError):
            log_event("awair_client_close_failed", level="debug")


def require_current_entry(config_id: str, entry: dict[str, Any]) -> None:
    # A replacement can reuse both IDs. Only the installed object owns this read.
    if registry.get(config_id) is not entry:
        raise HTTPException(status_code=409, detail={"error": "configuration_changed"})
    require_scope(entry)


async def trigger_refresh(device_or_config_id: str) -> dict[str, Any]:
    config_id = device_or_config_id if device_or_config_id in registry.entries else next(
        (
            key for key, value in registry.entries.items()
            if value.get("device_id") == device_or_config_id
        ),
        None,
    )
    if config_id is None:
        raise HTTPException(status_code=404, detail="configured device not found")
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="configured device not found")
    require_scope(entry)
    async with runtime_data.locks.setdefault(config_id, asyncio.Lock()):
        require_current_entry(config_id, entry)
        client = runtime_data.clients.get(config_id)
        try:
            if client is None:
                config = runtime_data.configs[config_id]
                client = await runtime_data.connector(config.device_ip)
                try:
                    require_current_entry(config_id, entry)
                except HTTPException:
                    if runtime_data.clients.get(config_id) is not client:
                        await _close(client)
                    raise
                if config.device_identity.startswith("awair-element_"):
                    client.expected_identity = config.device_identity
                runtime_data.clients[config_id] = client
            metrics = await client.latest()
        except (AwairTransportError, KeyError) as exc:
            require_current_entry(config_id, entry)
            if client is not None and runtime_data.clients.get(config_id) is client:
                runtime_data.clients.pop(config_id, None)
                await _close(client)
                require_current_entry(config_id, entry)
            category = exc.code if isinstance(exc, AwairTransportError) else "unreachable"
            _mark_stale(entry, category)
            raise HTTPException(status_code=503, detail={"error": category}) from exc
        require_current_entry(config_id, entry)
        state = _publish(entry, metrics)
        if state["stale"]:
            raise HTTPException(status_code=503, detail={"error": state["error_category"]})
        return {
            "device_id": entry["device_id"],
            "config_id": config_id,
            "state": state,
        }


async def _poll(config_id: str) -> None:
    while registry.get(config_id) is not None:
        config = runtime_data.configs.get(config_id)
        if config is None:
            return
        entry = registry.get(config_id) or {}
        failures = int(entry.get("consecutive_failures", 0))
        delay = min(3600, config.poll_interval_seconds * (2 ** min(failures, 5)))
        await asyncio.sleep(delay)
        for attempt in range(3):
            try:
                await trigger_refresh(config_id)
                break
            except HTTPException as exc:
                if isinstance(exc.detail, dict) and exc.detail.get("error") in {
                    "invalid_timestamp", "future_timestamp", "stale_observation",
                }:
                    break
                if attempt < 2:
                    await asyncio.sleep(min(4, 2**attempt))


async def apply_device_config(payload: AwairElement) -> dict[str, Any]:
    container = require_scope(payload.model_dump())
    payload = payload.model_copy(update={"container_id": container, "integration_id": provisioned_integration()})
    candidate: AwairLocalClient | None = None
    try:
        device_id = stable_device_id(payload.device_identity)
        candidate = await runtime_data.connector(payload.device_ip)
        if payload.device_identity.startswith("awair-element_"):
            info = await candidate.device_info()
            if info["device_identity"] != payload.device_identity:
                raise AwairTransportError("device_identity_mismatch")
            candidate.expected_identity = payload.device_identity
        initial = await candidate.latest()
    except asyncio.CancelledError:
        await _close(candidate)
        raise
    except ValueError as exc:
        await _close(candidate)
        raise HTTPException(status_code=422, detail={"error": "invalid_identity"}) from exc
    except AwairTransportError as exc:
        await _close(candidate)
        raise HTTPException(status_code=422, detail={"error": exc.code}) from exc
    except Exception as exc:
        await _close(candidate)
        log_event("awair_setup_failed", level="warning", error_type=type(exc).__name__)
        raise HTTPException(status_code=422, detail={"error": "unreachable"}) from exc

    if candidate is None:  # pragma: no cover - defensive type narrowing
        raise HTTPException(status_code=422, detail={"error": "unreachable"})
    return await _install_device(payload, device_id, candidate, initial)


async def _install_device(
    payload: AwairElement, device_id: str, candidate: AwairLocalClient | None,
    initial: dict[str, Any] | None,
) -> dict[str, Any]:
    """Online and offline replacements transfer ownership in the same transaction."""
    config_id = str(payload.config_id or payload.id)
    old_client: AwairLocalClient | None = None
    old_task: asyncio.Task | None = None
    try:
        async with runtime_data.config_lock:
            duplicate = next(
                (value for key, value in registry.entries.items() if key != config_id and value.get("device_id") == device_id),
                None,
            )
            if duplicate is not None:
                raise HTTPException(status_code=409, detail={"error": "device_already_configured"})
            previous = registry.get(config_id)
            if previous is not None and previous.get("device_id") != device_id:
                raise HTTPException(status_code=409, detail={"error": "device_identity_mismatch"})
            previous_config = runtime_data.configs.get(config_id)
            previous_state = registry.state_snapshots.get(config_id)
            old_client = runtime_data.clients.get(config_id)
            old_task = runtime_data.tasks.get(config_id)
            entry = {
                "config_id": config_id,
                "container_id": payload.container_id or runtime_context.auth.container_id,
                "integration_id": payload.integration_id,
                "device_id": device_id,
                "availability": "online",
                "consecutive_failures": 0,
            }
            try:
                runtime_data.configs[config_id] = payload
                if candidate is None:
                    runtime_data.clients.pop(config_id, None)
                else:
                    runtime_data.clients[config_id] = candidate
                registry.set(config_id, entry)
                if initial is None:
                    entry["availability"] = "unavailable"
                    _mark_stale(entry, "startup_unreachable")
                else:
                    _publish(entry, initial)
                runtime_data.tasks[config_id] = asyncio.create_task(_poll(config_id))
            except Exception:
                if previous_config is None:
                    runtime_data.configs.pop(config_id, None)
                else:
                    runtime_data.configs[config_id] = previous_config
                if old_client is None:
                    runtime_data.clients.pop(config_id, None)
                else:
                    runtime_data.clients[config_id] = old_client
                if previous is None:
                    registry.entries.pop(config_id, None)
                else:
                    registry.entries[config_id] = previous
                if previous_state is None:
                    registry.state_snapshots.pop(config_id, None)
                else:
                    registry.state_snapshots[config_id] = previous_state
                raise
    except (Exception, asyncio.CancelledError):
        await _close(candidate)
        raise
    await _retire(old_task, old_client if old_client is not candidate else None)
    _record_event("runtime.config.applied", registry.get(config_id) or {})
    log_event("config_applied")
    return build_config_apply_response(
        config_id=config_id,
        container_id=payload.container_id or runtime_context.auth.container_id,
        metadata={"device_id": device_id} if initial is not None else {"restored_offline": True},
    ).model_dump()


async def restore_device_config(payload: AwairElement) -> dict[str, Any]:
    """Restore a previously accepted config even while its device is offline."""
    container = require_scope(payload.model_dump())
    payload = payload.model_copy(update={"container_id": container, "integration_id": provisioned_integration()})
    try:
        return await apply_device_config(payload)
    except HTTPException as exc:
        if exc.status_code != 422:
            raise
        error = exc.detail.get("error") if isinstance(exc.detail, dict) else None
        if error not in {"unreachable", "http_error", "invalid_response", "host_resolution_failed"}:
            raise
    try:
        device_id = stable_device_id(payload.device_identity)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"error": "invalid_identity"}) from exc
    return await _install_device(payload, device_id, None, None)


async def _retire(task: asyncio.Task | None, client: AwairLocalClient | None) -> None:
    try:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
        await _close(client)


async def remove_device_config(config_id: str) -> bool:
    async with runtime_data.config_lock:
        task = runtime_data.tasks.pop(config_id, None)
        client = runtime_data.clients.pop(config_id, None)
        runtime_data.configs.pop(config_id, None)
        entry = registry.remove(config_id)
    await _retire(task, client)
    if entry is not None:
        _record_event("runtime.config.removed", entry)
    return entry is not None


async def apply_runtime_config_snapshot(payload: RuntimeConfigSnapshot) -> RuntimeConfigSyncResponse:
    require_scope(payload.model_dump())

    async def apply(config) -> None:
        parsed = AwairElement.model_validate(config.model_dump()).model_copy(update={
            "integration_id": config.integration_id or payload.integration_id,
            "container_id": config.container_id or payload.container_id,
        })
        await apply_device_config(parsed)

    response = await config_sync.apply_snapshot(
        snapshot=payload,
        active_config_ids=registry.ids(),
        apply_config=apply,
        remove_config=remove_device_config,
        get_active_config_ids=registry.ids,
    )
    return RuntimeConfigSyncResponse(**response.model_dump())


async def restore_runtime_config_snapshot(payload: RuntimeConfigSnapshot) -> RuntimeConfigSyncResponse:
    require_scope(payload.model_dump())

    async def restore(config) -> None:
        parsed = AwairElement.model_validate(config.model_dump()).model_copy(update={
            "integration_id": config.integration_id or payload.integration_id,
            "container_id": config.container_id or payload.container_id,
        })
        await restore_device_config(parsed)

    response = await config_sync.apply_snapshot(
        snapshot=payload,
        active_config_ids=registry.ids(),
        apply_config=restore,
        remove_config=remove_device_config,
        get_active_config_ids=registry.ids,
    )
    return RuntimeConfigSyncResponse(**response.model_dump())


@config_router.post("/config")
async def config(payload: AwairElement) -> RuntimeConfigApplyResponse:
    return RuntimeConfigApplyResponse.model_validate(await apply_device_config(payload))


class DeviceInfoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    device_ip: str = Field(min_length=1, max_length=255)


@config_router.post("/device-info")
async def device_info(payload: DeviceInfoRequest):
    candidate = None
    try:
        candidate = await runtime_data.connector(payload.device_ip)
        return await candidate.device_info()
    except AwairTransportError as exc:
        raise HTTPException(status_code=422, detail={"error": exc.code}) from exc
    finally:
        await _close(candidate)


@config_router.post("/configs/sync", response_model=RuntimeConfigSyncResponse)
@config_router.post("/config/sync", response_model=RuntimeConfigSyncResponse)
async def sync_configs(payload: RuntimeConfigSnapshot):
    return await apply_runtime_config_snapshot(payload)


@config_router.post("/deconfigure")
async def deconfigure_device(payload: DeconfigureConfig) -> RuntimeConfigRemoveResponse:
    config_id = str(payload.config.get("config_id") or payload.config.get("id") or "").strip()
    if not config_id:
        raise HTTPException(status_code=400, detail="Missing config id")
    return build_config_remove_response(
        config_id=config_id,
        removed=await remove_device_config(config_id),
    )


@config_router.post("/refresh")
async def refresh_device(payload: DeconfigureConfig):
    config_id = str(payload.config.get("config_id") or payload.config.get("id") or "").strip()
    if not config_id:
        raise HTTPException(status_code=400, detail="Missing config id")
    return await trigger_refresh(config_id)
