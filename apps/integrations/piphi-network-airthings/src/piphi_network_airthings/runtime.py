from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn
from uuid import uuid4
from weakref import WeakValueDictionary

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, SecretStr, model_validator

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
    SQLiteAutomationIdempotencyStore,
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
from piphi_runtime_kit_python.fastapi import (
    dispatch_automation_action_from_fastapi,
)
from piphi_runtime_kit_python.runtime.errors import CoreDeliveryError

from .cloud.client import (
    AirthingsCloudAuthError,
    AirthingsCloudClient,
    AirthingsCloudContractError,
    AirthingsCloudDeviceRemovedError,
    AirthingsCloudError,
    AirthingsCloudRateLimitError,
    AirthingsCloudRequestError,
    AirthingsCredentials,
    airthings_cloud_client_from_environment,
)
from .cloud.models import (
    MOLD_RISK_METRIC_KEY,
    AirthingsCloudDevice,
    AirthingsLatestSample,
    capabilities_for_device,
    supports_mold_risk,
)
from .manifest import load_manifest
from .runtime_auth import ScopedSnapshot, check_snapshot_scope
from .security import RuntimeSecretStore, StoredAirthingsSecrets, redact_sensitive


manifest = load_manifest()
INTEGRATION_ID = str(manifest.get("id") or "airthings-consumer-cloud-api")
INTEGRATION_NAME = str(manifest.get("name") or "Airthings (Consumer Cloud)")
INTEGRATION_VERSION = str(manifest.get("version") or "0.1.0")
MIN_POLL_INTERVAL_SECONDS = 360
DEFAULT_POLL_INTERVAL_SECONDS = MIN_POLL_INTERVAL_SECONDS
MAX_SAMPLE_AGE_SECONDS = 3600
MOLD_RISK_WINDOW_HOURS = 48
MAX_POLL_BACKOFF_SECONDS = 3600
logger = logging.getLogger(__name__)

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
    core_base_url=resolve_core_base_url("http://127.0.0.1:31419"),
)
runtime = starter.runtime
registry = starter.registry
telemetry_client = starter.telemetry_client
event_client = starter.event_client
config_sync = starter.config_sync
cloud_client = airthings_cloud_client_from_environment()
router = APIRouter()
_automation_ledger_path = Path(
    os.getenv(
        "PIPHI_AUTOMATION_LEDGER_PATH",
        "/.piphinetwork/automation-actions.sqlite3",
    )
)
automation_registry = AutomationRegistry(
    idempotency_store=SQLiteAutomationIdempotencyStore(_automation_ledger_path)
)
poll_tasks: dict[str, asyncio.Task[Any]] = {}
poll_status: dict[str, dict[str, Any]] = {}
runtime_secrets = RuntimeSecretStore()


class _ConfigSuperseded(HTTPException):
    def __init__(self) -> None:
        super().__init__(
            status_code=409,
            detail="Airthings configuration changed while the operation was in progress.",
        )


@dataclass(slots=True, weakref_slot=True)
class _ConfigLifecycle:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    generation: int = 0

    def require_generation(self, generation: int) -> None:
        if self.generation != generation:
            raise _ConfigSuperseded()


# Pending work retains the lifecycle, including while the configuration is absent.
_config_lifecycles: WeakValueDictionary[str, _ConfigLifecycle] = WeakValueDictionary()


def _config_lifecycle(config_id: str) -> _ConfigLifecycle:
    lifecycle = _config_lifecycles.get(config_id)
    if lifecycle is None:
        lifecycle = _ConfigLifecycle()
        _config_lifecycles[config_id] = lifecycle
    return lifecycle


def _require_current_entry(entry: dict[str, Any]) -> None:
    # Each successful apply installs a new entry, even for the same device.
    if registry.get(entry["config_id"]) is not entry:
        raise _ConfigSuperseded()


class _CurrentEntryDelivery:
    """Share the replacement lock for each SDK send attempt, including retries."""

    def __init__(
        self, entry: dict[str, Any], *, sample_recorded_at: str | None = None,
    ) -> None:
        self.entry = entry
        self.sample_recorded_at = sample_recorded_at

    async def send_metrics(self, **kwargs: Any) -> None:
        lifecycle = _config_lifecycle(self.entry["config_id"])
        async with lifecycle.lock:
            _require_current_entry(self.entry)
            await telemetry_client.send_metrics(**kwargs)
            if self.sample_recorded_at is not None:
                # Keep deduplication if a replacement acquires the lock before
                # the SDK task's completion callback gets to run.
                _mark_measurement_delivered(self.entry, self.sample_recorded_at)

    async def send_event(self, **kwargs: Any) -> bool:
        lifecycle = _config_lifecycle(self.entry["config_id"])
        async with lifecycle.lock:
            _require_current_entry(self.entry)
            return await event_client.send_event(**kwargs)


async def _refresh_all_state() -> None:
    for config_id in registry.ids():
        await poll_once(config_id)


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)


async def _refresh_registered_device(
    action_request: AutomationActionRequest,
) -> AutomationActionResult:
    config_id = str(action_request.config_id or "").strip()
    entry = registry.get(config_id)
    generation = entry.get("entry_generation") if entry is not None else None
    receipt_metadata = {"entry_generation": generation}
    try:
        if getattr(action_request, "entry_generation", generation) != generation:
            raise _ConfigSuperseded()
        await _read_and_store(config_id)
    except _ConfigSuperseded as exc:
        return AutomationActionResult.failure(
            str(exc.detail),
            retryable=True,
            metadata={"status_code": exc.status_code},
        )
    except AirthingsCloudError as exc:
        try:
            _raise_http_for_cloud_error(exc)
        except HTTPException as http_exc:
            return AutomationActionResult.failure(
                str(http_exc.detail),
                retryable=http_exc.status_code >= 500 or http_exc.status_code == 429,
                metadata={**receipt_metadata, "status_code": http_exc.status_code},
            )
        return AutomationActionResult.failure(
            "Airthings consumer cloud request failed.",
            metadata={**receipt_metadata, "status_code": 500},
        )
    state = registry.state_snapshots.get(config_id, {}).get("state", {})
    if state.get("stale") or not state.get("available"):
        return AutomationActionResult.failure(
            "No fresh Airthings sample is available.",
            retryable=True,
            metadata={**receipt_metadata, "status_code": 503},
        )
    return AutomationActionResult(
        status="success",
        result={
            "status": "ok",
            "config_id": config_id,
            "sampled_at": state.get("sampled_at"),
            "state": state,
        },
        metadata=receipt_metadata,
    )


automation_registry.action("refresh")(_refresh_registered_device)
for _event_name, _event_label in {
    "device.state_changed": "Airthings reading changed",
    "airthings.cloud.sample.failed": "Airthings cloud reading failed",
    "airthings.cloud.sample.recovered": "Airthings cloud reading recovered",
    "airthings.cloud.device.removed": "Airthings device left the selected account",
}.items():
    automation_registry.event(
        _event_name,
        label=_event_label,
        data_schema={"type": "object", "additionalProperties": True},
    )


class AirthingsCloudConfig(RuntimeConfig):
    client_id: SecretStr
    client_secret: SecretStr
    account_id: SecretStr
    device_ref: str | None = None
    serial_number: SecretStr | None = None
    device_name: str | None = None
    device_model: str | None = None
    poll_interval_seconds: int = Field(
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        ge=MIN_POLL_INTERVAL_SECONDS,
        le=86400,
    )

    @model_validator(mode="after")
    def require_device_selection(self) -> "AirthingsCloudConfig":
        if not str(self.device_ref or "").strip() and self.serial_number is None:
            raise ValueError("device_ref is required")
        return self


class DeconfigurePayload(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)


def set_cloud_client(client: AirthingsCloudClient) -> None:
    global cloud_client
    cloud_client = client


async def reset_runtime_state() -> None:
    logger.info(
        "airthings_runtime_reset_started active_configs=%s active_poll_tasks=%s recent_events=%s",
        len(registry.entries),
        len(poll_tasks),
        len(registry.recent_events),
    )
    for task in list(poll_tasks.values()):
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    poll_tasks.clear()
    for lifecycle in list(_config_lifecycles.values()):
        lifecycle.generation += 1
    poll_status.clear()
    runtime_secrets.clear()
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    runtime.auth.container_id = ""
    runtime.auth.internal_token = ""
    runtime.process_state.background_tasks.clear()
    runtime.process_state.current_generation = None
    logger.info("airthings_runtime_reset_completed")


def _credentials(config: AirthingsCloudConfig) -> AirthingsCredentials:
    return AirthingsCredentials(
        client_id=config.client_id.get_secret_value(),
        client_secret=config.client_secret.get_secret_value(),
    )


def _entry_credentials(entry: dict[str, Any]) -> AirthingsCredentials:
    stored = runtime_secrets.get(str(entry["config_id"]))
    if stored is None:
        raise AirthingsCloudAuthError("Airthings credentials are not available; reconfigure the integration.")
    return stored.credentials()


def _config_id(config: AirthingsCloudConfig) -> str:
    return str(getattr(config, "config_id", None) or config.id)


def _device_id(config: AirthingsCloudConfig) -> str:
    return str(config.device_ref or "").strip()


def _config_account_id(config: AirthingsCloudConfig) -> str:
    return config.account_id.get_secret_value().strip()


def _device_ref(account_id: str, serial_number: str) -> str:
    return hashlib.sha256(
        f"airthings-device-v1\0{account_id}\0{serial_number}".encode()
    ).hexdigest()[:32]


def _entry_serial(entry: dict[str, Any]) -> str:
    stored = runtime_secrets.get(str(entry["config_id"]))
    if stored is None:
        raise AirthingsCloudAuthError(
            "Airthings device selection is not available; reconfigure the integration."
        )
    return stored.serial_number.get_secret_value()


def _entry_account_id(entry: dict[str, Any]) -> str:
    stored = runtime_secrets.get(str(entry["config_id"]))
    if stored is None:
        raise AirthingsCloudAuthError(
            "Airthings account selection is not available; reconfigure the integration."
        )
    return stored.account_id.get_secret_value()


def _entry_log_label(entry: dict[str, Any]) -> str:
    reference = hashlib.sha256(
        str(entry.get("config_id") or entry.get("device_ref") or "unknown").encode()
    ).hexdigest()[:12]
    return f"config_ref={reference} device_model={entry.get('device_model') or 'unknown'}"


def _entry_name(entry: dict[str, Any]) -> str:
    return str(entry.get("device_model") or "Airthings device")


def _config_log_label(config: AirthingsCloudConfig) -> str:
    reference = hashlib.sha256(_config_id(config).encode()).hexdigest()[:12]
    return f"config_ref={reference} poll_interval_seconds={config.poll_interval_seconds}"


def _filtered_telemetry_payload(
    *,
    metrics: dict[str, Any],
    units: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, str] | None, list[str]]:
    filtered_metrics = {
        key: value
        for key, value in metrics.items()
        if value is not None
    }
    dropped_metrics = sorted(key for key, value in metrics.items() if value is None)
    if not units:
        return filtered_metrics, None, dropped_metrics
    filtered_units = {
        key: value
        for key, value in units.items()
        if key in filtered_metrics
    }
    return filtered_metrics, filtered_units or None, dropped_metrics


def _parse_sample_timestamp(recorded_at: str) -> datetime:
    normalized = str(recorded_at).replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        raise ValueError("sample timestamp must include a timezone")
    return parsed.astimezone(UTC)


def _sample_freshness(recorded_at: str, fetched_at: str) -> tuple[bool, int]:
    source_time = _parse_sample_timestamp(recorded_at)
    fetch_time = _parse_sample_timestamp(fetched_at)
    age_seconds = (fetch_time - source_time).total_seconds()
    if age_seconds < 0:
        raise AirthingsCloudContractError(
            "Airthings latest sample timestamp was unexpectedly in the future."
        )
    return age_seconds > MAX_SAMPLE_AGE_SECONDS, int(age_seconds)


def _mold_history(entry: dict[str, Any]) -> list[dict[str, Any]]:
    history = entry.get("mold_history")
    if isinstance(history, list):
        return history
    created: list[dict[str, Any]] = []
    entry["mold_history"] = created
    return created


def _mold_exposure_score(*, temperature_c: float, humidity_percent: float) -> float:
    humidity_factor = min(max((humidity_percent - 75.0) / 15.0, 0.0), 1.0)
    if temperature_c < 5.0 or temperature_c > 35.0:
        temperature_factor = 0.35
    elif temperature_c < 10.0 or temperature_c > 30.0:
        temperature_factor = 0.6
    else:
        temperature_factor = 1.0
    return humidity_factor * temperature_factor


def _compute_mold_risk_level(
    *,
    entry: dict[str, Any],
    sample: AirthingsLatestSample,
) -> int | None:
    if not supports_mold_risk(entry.get("device_model")):
        return None

    temperature_c = sample.metrics.get("temperature_c")
    humidity_percent = sample.metrics.get("humidity_percent")
    if temperature_c is None or humidity_percent is None:
        return None

    sample_time = _parse_sample_timestamp(sample.recorded_at)
    cutoff = sample_time - timedelta(hours=MOLD_RISK_WINDOW_HOURS)
    history = _mold_history(entry)
    retained = [
        item for item in history
        if isinstance(item, dict)
        and "recorded_at" in item
        and _parse_sample_timestamp(str(item["recorded_at"])) >= cutoff
    ]
    retained = [
        item for item in retained
        if str(item.get("recorded_at")) != sample.recorded_at
    ]
    retained.append(
        {
            "recorded_at": sample.recorded_at,
            "temperature_c": float(temperature_c),
            "humidity_percent": float(humidity_percent),
        }
    )
    retained.sort(key=lambda item: str(item["recorded_at"]))
    history[:] = retained

    window_seconds = float(timedelta(hours=MOLD_RISK_WINDOW_HOURS).total_seconds())
    poll_interval_seconds = max(
        int(entry.get("poll_interval_seconds") or DEFAULT_POLL_INTERVAL_SECONDS),
        MIN_POLL_INTERVAL_SECONDS,
    )
    weighted_exposure = 0.0
    covered_seconds = 0.0

    for index, item in enumerate(retained):
        current_time = _parse_sample_timestamp(str(item["recorded_at"]))
        if index + 1 < len(retained):
            next_time = _parse_sample_timestamp(str(retained[index + 1]["recorded_at"]))
            interval_seconds = max((next_time - current_time).total_seconds(), 0.0)
        else:
            interval_seconds = float(poll_interval_seconds)
        weighted_exposure += _mold_exposure_score(
            temperature_c=float(item["temperature_c"]),
            humidity_percent=float(item["humidity_percent"]),
        ) * interval_seconds
        covered_seconds += interval_seconds

    if covered_seconds <= 0:
        return None

    average_exposure = weighted_exposure / covered_seconds
    coverage_factor = min(covered_seconds / window_seconds, 1.0)
    risk_level = round(max(min(average_exposure * coverage_factor * 10.0, 10.0), 0.0))
    logger.info(
        "airthings_mold_risk_computed %s sampled_at=%s risk_level=%s coverage_hours=%.2f",
        _entry_log_label(entry),
        sample.recorded_at,
        risk_level,
        covered_seconds / 3600.0,
    )
    return int(risk_level)


def _append_runtime_event(
    *,
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
    severity: str = "info",
) -> None:
    registry.append_event(
        build_local_event_record(
            event_type=event_type,
            device=redact_sensitive(device),
            payload=redact_sensitive(payload or {}),
            source=INTEGRATION_ID,
            severity=severity,
        )
    )


def _handle_event_delivery_error(exc: Exception, context: dict[str, Any]) -> None:
    if isinstance(exc, _ConfigSuperseded):
        return
    if isinstance(exc, CoreDeliveryError):
        logger.warning(
            "Airthings cloud event delivery failed for event=%s device=%s error=%s",
            context.get("event_type"),
            context.get("device_id"),
            type(exc).__name__,
        )
        return
    logger.warning(
        "Airthings cloud event delivery raised unexpected error for event=%s device=%s error=%r",
        context.get("event_type"),
        context.get("device_id"),
        type(exc).__name__,
    )


def _handle_event_delivery_skipped(reason: str, context: dict[str, Any]) -> None:
    logger.warning(
        "Airthings cloud event delivery skipped for event=%s device=%s reason=%s",
        context.get("event_type"),
        context.get("device_id"),
        reason,
    )


def _handle_telemetry_delivery_error(exc: Exception, context: dict[str, Any]) -> None:
    if isinstance(exc, _ConfigSuperseded):
        return
    if isinstance(exc, CoreDeliveryError):
        logger.warning(
            "Airthings cloud telemetry delivery failed for device=%s error=%s",
            context.get("device_id"),
            type(exc).__name__,
        )
        return
    logger.warning(
        "Airthings cloud telemetry delivery raised unexpected error for device=%s error=%r",
        context.get("device_id"),
        type(exc).__name__,
    )


def _handle_telemetry_delivery_skipped(reason: str, context: dict[str, Any]) -> None:
    logger.warning(
        "Airthings cloud telemetry delivery skipped for device=%s reason=%s",
        context.get("device_id"),
        reason,
    )


def _schedule_runtime_event_delivery(
    *,
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
    severity: str = "info",
    require_current: bool = True,
) -> None:
    _append_runtime_event(
        event_type=event_type,
        device=device,
        payload=payload,
        severity=severity,
    )
    schedule_event_delivery(
        process_state=runtime.process_state,
        event_client=_CurrentEntryDelivery(device) if require_current else event_client,
        auth_context=runtime.auth,
        event_type=event_type,
        device=device,
        payload=payload,
        source=INTEGRATION_ID,
        severity=severity,
        on_error=_handle_event_delivery_error,
        on_skipped=_handle_event_delivery_skipped,
    )


def _update_poll_status(config_id: str, **updates: Any) -> None:
    current = poll_status.get(config_id, {})
    current.update(updates)
    poll_status[config_id] = current


def _record_poll_failure(config_id: str, exc: AirthingsCloudError, failed_at: str) -> None:
    _update_poll_status(
        config_id,
        last_poll_failed_at=failed_at,
        last_poll_error=_safe_poll_error(exc),
        retry_after_seconds=(
            exc.retry_after_seconds if isinstance(exc, AirthingsCloudRateLimitError) else None
        ),
    )


def _utc_now_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


def _record_heartbeat_delivery(
    config_id: str,
    entry: dict[str, Any],
    task: asyncio.Future[bool],
) -> None:
    if registry.get(config_id) is not entry:
        return
    try:
        delivered = task.result()
    except asyncio.CancelledError:
        return
    except Exception as exc:
        _update_poll_status(config_id, last_core_delivery_error=type(exc).__name__)
        return
    if delivered:
        _update_poll_status(
            config_id,
            last_core_heartbeat_at=_utc_now_iso(),
            last_core_delivery_error=None,
        )
    else:
        _update_poll_status(config_id, last_core_delivery_error="delivery_failed")


def _record_measurement_delivery(
    entry: dict[str, Any],
    sample_recorded_at: str,
    task: asyncio.Future[bool],
) -> None:
    if registry.get(entry["config_id"]) is not entry:
        return
    if entry.get("pending_sample_at") == sample_recorded_at:
        entry.pop("pending_sample_at", None)
    try:
        delivered = task.result()
    except asyncio.CancelledError:
        return
    except Exception:
        return
    if delivered:
        _mark_measurement_delivered(entry, sample_recorded_at)


def _mark_measurement_delivered(entry: dict[str, Any], sample_recorded_at: str) -> None:
    last_delivered = entry.get("last_delivered_sample_at")
    if (
        not last_delivered
        or _parse_sample_timestamp(sample_recorded_at) > _parse_sample_timestamp(last_delivered)
    ):
        entry["last_delivered_sample_at"] = sample_recorded_at


def _latest_poll_metadata() -> dict[str, str | None]:
    statuses = list(poll_status.values())
    last_polled_values = sorted(
        str(status["last_polled_at"])
        for status in statuses
        if status.get("last_polled_at")
    )
    heartbeat_values = sorted(
        str(status["last_core_heartbeat_at"])
        for status in statuses
        if status.get("last_core_heartbeat_at")
    )
    sample_values = sorted(
        str(status["last_sample_recorded_at"])
        for status in statuses
        if status.get("last_sample_recorded_at")
    )
    return {
        "last_polled_at": last_polled_values[-1] if last_polled_values else None,
        "last_core_heartbeat_at": heartbeat_values[-1] if heartbeat_values else None,
        "last_sample_recorded_at": sample_values[-1] if sample_values else None,
    }


async def _fetch_latest_sample(entry: dict[str, Any]) -> tuple[AirthingsCloudDevice | None, AirthingsLatestSample]:
    sample = await cloud_client.latest_sample(
        credentials=_entry_credentials(entry),
        account_id=_entry_account_id(entry),
        serial_number=_entry_serial(entry),
    )
    return None, sample


def _update_state_snapshot(
    *,
    config_id: str,
    entry: dict[str, Any],
    sample: AirthingsLatestSample,
    polled_at: str,
) -> None:
    previous_state = dict(
        registry.state_snapshots.get(config_id, {}).get("state", {})
    )
    previous_at = previous_state.get("sampled_at")
    source = _parse_sample_timestamp(sample.recorded_at)
    previous = _parse_sample_timestamp(previous_at) if previous_at else None
    duplicate = source == previous
    try:
        stale, stale_age_seconds = _sample_freshness(sample.recorded_at, polled_at)
    except AirthingsCloudContractError:
        stale, stale_age_seconds = True, None
    if previous is not None and source < previous:
        stale = True
    if not any(value is not None for value in sample.metrics.values()):
        # A timestamp alone cannot make this a new observation.
        stale, stale_age_seconds = True, None
    elif duplicate and any(previous_state.get(k) != v for k, v in sample.metrics.items()):
        stale = True

    was_offline = entry.get("poll_health") in {"offline", "removed"}
    if stale:
        # A successful fetch is still a heartbeat, but cannot advance the observation.
        if not was_offline:
            entry["poll_health"] = "stale"
        if previous is not None:
            age = (_parse_sample_timestamp(polled_at) - previous).total_seconds()
            stale_age_seconds = max(0, int(age))
        registry.update_state(
            config_id,
            {
                **previous_state,
                "connected": True,
                "available": False,
                "stale": True,
                "stale_age_seconds": stale_age_seconds,
                "fetched_at": polled_at,
                "last_polled_at": polled_at,
            },
        )
    else:
        _store_fresh_sample(entry, sample, polled_at, previous_state, duplicate, stale_age_seconds)
        entry["poll_health"] = "online"
        entry["consecutive_failures"] = 0
        if was_offline:
            _schedule_runtime_event_delivery(
                event_type="airthings.cloud.sample.recovered",
                device=entry,
                payload={"recorded_at": sample.recorded_at},
            )
        _update_poll_status(
            config_id,
            last_poll_succeeded=polled_at,
            last_poll_error=None,
            retry_after_seconds=None,
            consecutive_failures=0,
        )
    _update_poll_status(
        config_id,
        last_polled_at=polled_at,
        last_sample_recorded_at=previous_at if stale else sample.recorded_at,
    )
    _schedule_poll_heartbeat(config_id, entry, polled_at)


def _store_fresh_sample(
    entry: dict[str, Any],
    sample: AirthingsLatestSample,
    polled_at: str,
    previous_state: dict[str, Any],
    duplicate: bool,
    stale_age_seconds: int,
) -> None:
    derived_metrics = dict(sample.metrics)
    derived_units = dict(sample.units)
    mold_risk_level = (
        previous_state.get(MOLD_RISK_METRIC_KEY)
        if duplicate else _compute_mold_risk_level(entry=entry, sample=sample)
    )
    if mold_risk_level is not None:
        derived_metrics[MOLD_RISK_METRIC_KEY] = mold_risk_level
        derived_units[MOLD_RISK_METRIC_KEY] = "score"

    state_payload = sample.state_payload()
    if mold_risk_level is not None:
        state_payload[MOLD_RISK_METRIC_KEY] = mold_risk_level
    registry.update_state(
        entry["config_id"],
        {
            **state_payload,
            "connected": True,
            "available": True,
            "stale": False,
            "stale_age_seconds": stale_age_seconds,
            "source_observed_at": sample.recorded_at,
            "fetched_at": polled_at,
            "last_success_at": polled_at,
            "device_ref": entry["device_ref"],
            "device_model": entry.get("device_model"),
            "name": _entry_name(entry),
            "last_polled_at": polled_at,
            "last_error": None,
            "error_class": None,
            "reauth_required": False,
            "repair": None,
            "retry_after_seconds": None,
        },
    )
    changed_metrics = sorted(
        key
        for key, value in derived_metrics.items()
        if value is not None and previous_state.get(key) != value
    )
    if previous_state.get("sampled_at") and changed_metrics:
        _schedule_runtime_event_delivery(
            event_type="device.state_changed",
            device=entry,
            payload={
                "changed_metrics": changed_metrics,
                "source_observed_at": sample.recorded_at,
            },
        )
    metrics = dict(derived_metrics)
    filtered_metrics, filtered_units, dropped_metrics = _filtered_telemetry_payload(
        metrics=metrics,
        units=derived_units,
    )
    if dropped_metrics:
        logger.info(
            "airthings_telemetry_filtered %s sampled_at=%s sent_metrics=%s dropped_metrics=%s",
            _entry_log_label(entry),
            sample.recorded_at,
            sorted(filtered_metrics.keys()),
            dropped_metrics,
        )
    sample_is_pending = entry.get("pending_sample_at") == sample.recorded_at
    sample_was_delivered = entry.get("last_delivered_sample_at") == sample.recorded_at
    if not sample_was_delivered and not sample_is_pending:
        entry["pending_sample_at"] = sample.recorded_at
        measurement_task = schedule_telemetry_delivery(
            process_state=runtime.process_state,
            telemetry_client=_CurrentEntryDelivery(entry, sample_recorded_at=sample.recorded_at),
            auth_context=runtime.auth,
            config_id=str(entry["config_id"]),
            device_id=str(entry["device_ref"]),
            metrics=filtered_metrics,
            container_id=entry.get("container_id"),
            units=filtered_units,
            timestamp=sample.recorded_at,
            on_error=_handle_telemetry_delivery_error,
            on_skipped=_handle_telemetry_delivery_skipped,
        )
        measurement_task.add_done_callback(
            lambda task: _record_measurement_delivery(
                entry,
                sample.recorded_at,
                task,
            )
        )
        logger.info(
            "airthings_sample_delivery_scheduled %s sampled_at=%s metric_count=%s",
            _entry_log_label(entry),
            sample.recorded_at,
            len(filtered_metrics),
        )
    elif sample_was_delivered:
        logger.info(
            "airthings_sample_unchanged %s sampled_at=%s",
            _entry_log_label(entry),
            sample.recorded_at,
        )
    else:
        logger.info(
            "airthings_sample_delivery_pending %s sampled_at=%s",
            _entry_log_label(entry),
            sample.recorded_at,
        )


def _schedule_poll_heartbeat(config_id: str, entry: dict[str, Any], polled_at: str) -> None:
    heartbeat_task = schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=_CurrentEntryDelivery(entry),
        auth_context=runtime.auth,
        config_id=str(entry["config_id"]),
        device_id=str(entry["device_ref"]),
        metrics={"connected": True, "read_failed": False},
        container_id=entry.get("container_id"),
        timestamp=polled_at,
        on_error=_handle_telemetry_delivery_error,
        on_skipped=_handle_telemetry_delivery_skipped,
    )
    heartbeat_task.add_done_callback(
        lambda task: _record_heartbeat_delivery(config_id, entry, task)
    )
    logger.info(
        "airthings_poll_heartbeat_scheduled %s polled_at=%s",
        _entry_log_label(entry),
        polled_at,
    )


async def _read_and_store(config_id: str) -> AirthingsLatestSample:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    logger.info("Polling Airthings cloud latest sample for %s", _entry_log_label(entry))
    attempted_at = _utc_now_iso()
    _update_poll_status(
        config_id,
        last_poll_started=asyncio.get_running_loop().time(),
        last_poll_attempted_at=attempted_at,
    )
    try:
        _device, sample = await _fetch_latest_sample(entry)
    except AirthingsCloudError as exc:
        _require_current_entry(entry)
        _record_poll_failure(config_id, exc, _utc_now_iso())
        raise
    polled_at = _utc_now_iso()
    _require_current_entry(entry)
    _update_state_snapshot(
        config_id=config_id,
        entry=entry,
        sample=sample,
        polled_at=polled_at,
    )
    logger.info(
        "airthings_sample_fetched %s polled_at=%s sampled_at=%s metric_count=%s",
        _entry_log_label(entry),
        polled_at,
        sample.recorded_at,
        len([value for value in sample.metrics.values() if value is not None]),
    )
    return sample


async def poll_once(config_id: str) -> None:
    """Run one production poll, including its normal offline telemetry path."""
    entry = registry.get(config_id)
    try:
        await _read_and_store(config_id)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        if entry is not None and registry.get(config_id) is entry:
            safe_error = _safe_poll_error(exc)
            removed = isinstance(exc, AirthingsCloudDeviceRemovedError)
            next_health = "removed" if removed else "offline"
            first_offline_transition = entry.get("poll_health") != next_health
            entry["poll_health"] = next_health
            entry["consecutive_failures"] = int(entry.get("consecutive_failures") or 0) + 1
            previous_state = dict(
                registry.state_snapshots.get(config_id, {}).get("state", {})
            )
            retry_after_seconds = (
                exc.retry_after_seconds
                if isinstance(exc, AirthingsCloudRateLimitError)
                else None
            )
            repair = (
                {
                    "action": "reauthenticate",
                    "message": "Update the Airthings client credentials and retry without changing the selected device.",
                    "preserve_device_ref": True,
                }
                if isinstance(exc, AirthingsCloudAuthError)
                else (
                    {
                        "action": "select_device",
                        "message": "Confirm that the selected device still belongs to the selected Airthings account.",
                        "preserve_device_ref": True,
                    }
                    if removed
                    else None
                )
            )
            registry.update_state(
                config_id,
                {
                    **previous_state,
                    "connected": False,
                    "available": False,
                    "stale": True,
                    "device_ref": entry["device_ref"],
                    "device_model": entry.get("device_model"),
                    "name": _entry_name(entry),
                    "last_error": safe_error,
                    "error_class": _poll_error_class(exc),
                    "reauth_required": isinstance(exc, AirthingsCloudAuthError),
                    "repair": repair,
                    "retry_after_seconds": retry_after_seconds,
                    "last_success_at": previous_state.get("last_success_at"),
                    "last_poll_failed_at": _utc_now_iso(),
                },
            )
            schedule_telemetry_delivery(
                process_state=runtime.process_state,
                telemetry_client=_CurrentEntryDelivery(entry),
                auth_context=runtime.auth,
                config_id=str(config_id),
                device_id=str(entry["device_ref"]),
                metrics={"connected": False, "read_failed": True},
                container_id=entry.get("container_id"),
                timestamp=registry.state_snapshots.get(config_id, {}).get("last_updated"),
                on_error=_handle_telemetry_delivery_error,
                on_skipped=_handle_telemetry_delivery_skipped,
            )
            if first_offline_transition:
                _schedule_runtime_event_delivery(
                    event_type=(
                        "airthings.cloud.device.removed"
                        if removed
                        else "airthings.cloud.sample.failed"
                    ),
                    device=entry,
                    payload={"error": safe_error},
                    severity="warning",
                )
            logger.warning(
                "Airthings cloud poll failed for %s error_class=%s",
                _entry_log_label(entry),
                _poll_error_class(exc),
            )


async def _poll_config(config_id: str, entry: dict[str, Any]) -> None:
    interval_seconds = entry["poll_interval_seconds"]
    logger.info("airthings_poll_started config_id=%s interval_seconds=%s", config_id, interval_seconds)
    while registry.get(config_id) is entry:
        try:
            delay = _poll_delay(entry, interval_seconds)
            _update_poll_status(
                config_id,
                next_poll_due=(
                    asyncio.get_running_loop().time() + delay
                ),
            )
            await asyncio.sleep(delay)
            if registry.get(config_id) is entry:
                await poll_once(config_id)
        except asyncio.CancelledError:
            logger.info("airthings_poll_stopped config_id=%s", config_id)
            raise


def _poll_delay(entry: dict[str, Any], interval_seconds: int) -> float:
    config_id = str(entry.get("config_id") or "")
    status = poll_status.get(config_id, {})
    retry_after = status.get("retry_after_seconds")
    if isinstance(retry_after, (int, float)):
        return min(
            max(float(interval_seconds), max(float(retry_after), 0.0)),
            float(MAX_POLL_BACKOFF_SECONDS),
        )
    failures = min(int(entry.get("consecutive_failures") or 0), 4)
    return min(
        float(interval_seconds) * (2**failures),
        float(MAX_POLL_BACKOFF_SECONDS),
    )


async def _ensure_known_device(config: AirthingsCloudConfig) -> AirthingsCloudDevice:
    account_id = _config_account_id(config)
    try:
        devices = await cloud_client.list_devices(
            _credentials(config), account_id=account_id
        )
    except AirthingsCloudError as exc:
        _raise_http_for_cloud_error(exc)
    requested_ref = str(config.device_ref or "").strip()
    requested_serial = (
        config.serial_number.get_secret_value().strip()
        if config.serial_number is not None
        else ""
    )
    for device in devices:
        candidate_ref = _device_ref(account_id, device.serial_number)
        if candidate_ref == requested_ref or device.serial_number == requested_serial:
            logger.info(
                "airthings_device_matched %s discovered_name=%s discovered_model=%s available_sensors=%s",
                _config_log_label(config),
                device.name,
                device.device_type,
                list(device.sensors),
            )
            return device
    raise HTTPException(
        status_code=404,
        detail="The selected Airthings device was not found in the selected account.",
    )


def _require_unique_device(config_id: str, account_id: str, selected_device_ref: str) -> None:
    duplicate = next(
        (
            existing_id
            for existing_id, existing in registry.entries.items()
            if existing_id != config_id
            and runtime_secrets.get(existing_id) is not None
            and runtime_secrets.get(existing_id).account_id.get_secret_value() == account_id
            and str(existing.get("device_ref")) == selected_device_ref
        ),
        None,
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=409,
            detail="The selected Airthings account and device are already configured.",
        )


def _register_config(
    config: AirthingsCloudConfig,
    device: AirthingsCloudDevice,
    selected_device_ref: str,
    previous_entry: dict[str, Any] | None,
) -> dict[str, Any]:
    config_id = _config_id(config)
    previous_secrets = runtime_secrets.get(config_id)
    previous_sample_at = (
        previous_entry.get("last_delivered_sample_at")
        if previous_entry is not None
        else None
    )
    previous_task = poll_tasks.pop(config_id, None)
    if previous_task is not None:
        previous_task.cancel()
    entry = {
        "config_id": config_id,
        "entry_generation": uuid4().hex,
        "device_id": selected_device_ref,
        "container_id": getattr(config, "container_id", None),
        "integration_id": getattr(config, "integration_id", None) or INTEGRATION_ID,
        "device_ref": selected_device_ref,
        "device_model": config.device_model or device.device_type,
        "poll_interval_seconds": config.poll_interval_seconds,
        "known_sensors": list(device.sensors),
        "reconfigured": previous_entry is not None,
    }
    runtime_secrets.set(
        config_id,
        StoredAirthingsSecrets(
            client_id=config.client_id,
            client_secret=config.client_secret,
            account_id=config.account_id,
            serial_number=SecretStr(device.serial_number),
        ),
    )
    if previous_secrets is not None:
        cloud_client.forget_credentials(previous_secrets.credentials())
    if previous_sample_at:
        entry["last_delivered_sample_at"] = previous_sample_at
    if previous_entry is not None:
        for key in ("mold_history", "poll_health", "consecutive_failures"):
            if key in previous_entry:
                entry[key] = previous_entry[key]
    previous_state = registry.state_snapshots.get(config_id, {}).get("state", {})
    registry.set(config_id, entry)
    registry.update_state(
        config_id,
        {
            **previous_state,
            "connected": False,
            "device_ref": entry["device_ref"],
            "device_model": entry.get("device_model"),
            "name": _entry_name(entry),
        },
    )
    _update_poll_status(config_id, configured_at=registry.state_snapshots[config_id]["last_updated"])
    logger.info(
        "airthings_config_registered %s device_name=%s known_sensors=%s",
        _entry_log_label(entry),
        _entry_name(entry),
        entry["known_sensors"],
    )
    return entry


async def apply_config(config: AirthingsCloudConfig) -> dict[str, Any]:
    config_id = _config_id(config)
    account_id = _config_account_id(config)
    lifecycle = _config_lifecycle(config_id)
    generation = lifecycle.generation
    previous_entry = registry.get(config_id)
    logger.info("airthings_config_apply_started %s", _config_log_label(config))
    try:
        device = await _ensure_known_device(config)
    except Exception:
        lifecycle.require_generation(generation)
        raise
    lifecycle.require_generation(generation)
    selected_device_ref = _device_ref(account_id, device.serial_number)
    _require_unique_device(config_id, account_id, selected_device_ref)
    if previous_entry is not None and previous_entry.get("device_ref") != selected_device_ref:
        raise HTTPException(
            status_code=409,
            detail=(
                "A reconfigure cannot change Airthings device identity; "
                "create a new configuration for the other device."
            ),
        )
    # Resolve the first read before registration so cancellation cannot leave a
    # registered device with no poller. Provider errors still allow a first install.
    attempted_at = _utc_now_iso()
    started_at = asyncio.get_running_loop().time()
    sample: AirthingsLatestSample | None = None
    read_error: Exception | None = None
    try:
        sample = await cloud_client.latest_sample(
            credentials=_credentials(config),
            account_id=account_id,
            serial_number=device.serial_number,
        )
    except Exception as exc:
        lifecycle.require_generation(generation)
        if previous_entry is not None:
            if isinstance(exc, AirthingsCloudError):
                _raise_http_for_cloud_error(exc)
            raise
        read_error = exc
    # Keep the fetch time even if publication delays registration.
    polled_at = _utc_now_iso()

    async with lifecycle.lock:
        lifecycle.require_generation(generation)
        _require_unique_device(config_id, account_id, selected_device_ref)
        entry = _register_config(config, device, selected_device_ref, previous_entry)
        lifecycle.generation += 1

    _update_poll_status(
        config_id, last_poll_started=started_at, last_poll_attempted_at=attempted_at,
    )
    initial_error: str | None = None
    try:
        if read_error is not None:
            if isinstance(read_error, AirthingsCloudError):
                _record_poll_failure(config_id, read_error, polled_at)
            raise read_error
        if sample is None:
            raise AirthingsCloudContractError("No Airthings sample was returned.")
        _update_state_snapshot(
            config_id=config_id,
            entry=entry,
            sample=sample,
            polled_at=polled_at,
        )
        logger.info(
            "airthings_initial_read_completed %s poll_health=%s",
            _entry_log_label(entry),
            entry["poll_health"],
        )
    except Exception as exc:
        initial_error = _safe_poll_error(exc)
        entry["poll_health"] = "offline"
        registry.update_state(
            config_id,
            {
                "connected": False,
                "available": False,
                "stale": True,
                "device_ref": entry["device_ref"],
                "device_model": entry.get("device_model"),
                "name": _entry_name(entry),
                "last_error": initial_error,
                "error_class": _poll_error_class(exc),
                "reauth_required": isinstance(exc, AirthingsCloudAuthError),
            },
        )
        _schedule_runtime_event_delivery(
            event_type="airthings.cloud.initial_read.failed",
            device=entry,
            payload={"error": initial_error},
            severity="warning",
        )
        logger.warning(
            "Initial Airthings cloud read failed for %s error_class=%s",
            _entry_log_label(entry),
            _poll_error_class(exc),
        )

    poll_tasks[config_id] = create_tracked_task(
        _poll_config(config_id, entry),
        process_state=runtime.process_state,
    )
    logger.info(
        "airthings_config_apply_completed %s initial_error=%s poll_task_active=%s",
        _entry_log_label(entry),
        initial_error or "none",
        config_id in poll_tasks,
    )
    _schedule_runtime_event_delivery(
        event_type="device.configured",
        device=entry,
        payload={
            "device_model": entry.get("device_model"),
            "initial_error": initial_error,
            "reconfigured": previous_entry is not None,
        },
    )
    return entry


async def remove_config(config_id: str) -> bool:
    logger.info("airthings_config_remove_started config_id=%s", config_id)
    lifecycle = _config_lifecycle(config_id)
    async with lifecycle.lock:
        lifecycle.generation += 1
        task = poll_tasks.pop(config_id, None)
        if task is not None:
            task.cancel()
        removed = registry.remove(config_id)
        poll_status.pop(config_id, None)
        stored_secrets = runtime_secrets.get(config_id)
        runtime_secrets.remove(config_id)
        if stored_secrets is not None:
            cloud_client.forget_credentials(stored_secrets.credentials())
    if removed is None:
        logger.info("airthings_config_remove_skipped config_id=%s reason=not_found", config_id)
        return False
    _schedule_runtime_event_delivery(
        event_type="device.deconfigured",
        device=removed,
        payload={"device_ref": removed.get("device_ref")},
        require_current=False,
    )
    if task is not None:
        try:
            await task
        except asyncio.CancelledError:
            pass
    logger.info("airthings_config_remove_completed %s", _entry_log_label(removed))
    return True


async def _discover_devices(
    *,
    client_id: str,
    client_secret: str,
    account_id: str,
    device_ref: str | None = None,
) -> list[dict[str, Any]]:
    credentials = AirthingsCredentials(client_id=client_id, client_secret=client_secret)
    devices = await cloud_client.list_devices(credentials, account_id=account_id)
    if device_ref:
        devices = [
            device
            for device in devices
            if _device_ref(account_id, device.serial_number) == device_ref
        ]
    logger.info(
        "airthings_discovery_completed filtered=%s discovered=%s",
        bool(device_ref),
        len(devices),
    )
    return [
        device.to_discovery_record(
            device_ref=_device_ref(account_id, device.serial_number)
        )
        for device in devices
    ]


def _raise_http_for_cloud_error(exc: AirthingsCloudError) -> NoReturn:
    if isinstance(exc, AirthingsCloudAuthError):
        raise HTTPException(
            status_code=401,
            detail="Airthings consumer cloud credentials or account access were rejected.",
        ) from exc
    if isinstance(exc, AirthingsCloudRateLimitError):
        headers = None
        if exc.retry_after_seconds is not None:
            headers = {"Retry-After": str(max(int(exc.retry_after_seconds), 0))}
        raise HTTPException(
            status_code=429,
            detail="Airthings consumer cloud rate limit exceeded.",
            headers=headers,
        ) from exc
    if isinstance(exc, AirthingsCloudDeviceRemovedError):
        raise HTTPException(
            status_code=404,
            detail="The selected Airthings device is no longer available in the selected account.",
        ) from exc
    if isinstance(exc, AirthingsCloudRequestError):
        raise HTTPException(
            status_code=502,
            detail="Airthings consumer cloud request failed.",
        ) from exc
    raise exc


def _safe_poll_error(exc: Exception) -> str:
    if isinstance(exc, AirthingsCloudAuthError):
        return "Airthings consumer cloud credentials were rejected."
    if isinstance(exc, AirthingsCloudRateLimitError):
        return "Airthings consumer cloud rate limit exceeded."
    if isinstance(exc, AirthingsCloudDeviceRemovedError):
        return "The selected Airthings device is no longer available in the selected account."
    if isinstance(exc, AirthingsCloudError):
        return "Airthings consumer cloud request failed."
    return "Airthings poll failed."


def _poll_error_class(exc: Exception) -> str:
    if isinstance(exc, AirthingsCloudAuthError):
        return "authentication"
    if isinstance(exc, AirthingsCloudRateLimitError):
        return "rate_limit"
    if isinstance(exc, AirthingsCloudDeviceRemovedError):
        return "device_removed"
    if isinstance(exc, AirthingsCloudContractError):
        return "provider_contract"
    if isinstance(exc, AirthingsCloudRequestError):
        return "transient_outage"
    return "runtime_error"


async def _extract_discovery_inputs(
    request: Request,
    payload: IntegrationDiscoveryRequest | None,
) -> dict[str, Any]:
    if payload is not None and isinstance(payload.inputs, dict) and payload.inputs:
        return dict(payload.inputs)

    try:
        raw_payload = await request.json()
    except json.JSONDecodeError:
        return {}

    if not isinstance(raw_payload, dict):
        return {}

    raw_inputs = raw_payload.get("inputs")
    if isinstance(raw_inputs, dict):
        return dict(raw_inputs)

    return {
        key: value
        for key, value in raw_payload.items()
        if key not in {"container_id", "driver_pid"}
    }


def _build_entities_payload() -> list[dict[str, Any]]:
    entities: list[dict[str, Any]] = []
    for config_id, entry in registry.entries.items():
        latest_state = registry.state_snapshots.get(config_id, {}).get("state", {})
        sample = None
        if latest_state:
            sample = AirthingsLatestSample(
                serial_number="redacted",
                recorded_at=str(latest_state.get("sampled_at") or ""),
                metrics={
                    key: latest_state.get(key)
                    for key in (
                        "radon_short_term_bqm3",
                        "radon_long_term_bqm3",
                        MOLD_RISK_METRIC_KEY,
                        "temperature_c",
                        "humidity_percent",
                        "pressure_hpa",
                        "co2_ppm",
                        "voc_ppb",
                        "pm1_ugm3",
                        "pm25_ugm3",
                        "battery_percent",
                        "rssi_dbm",
                    )
                },
                units={},
                relay_device_type=latest_state.get("relay_device_type"),
            )
        device = AirthingsCloudDevice(
            serial_number="redacted",
            name=_entry_name(entry),
            device_type=entry.get("device_model"),
            sensors=list(entry.get("known_sensors") or []),
        )
        entities.append(
            {
                "id": f"device:{config_id}",
                "name": _entry_name(entry),
                "config_id": config_id,
                "device_id": entry["device_ref"],
                "device_class": "air_quality_monitor",
                "entity_type": "sensor",
                "capabilities": capabilities_for_device(device, sample),
                "available_commands": [
                    {
                        "id": "refresh",
                        "label": "Refresh",
                        "description": "Fetch the latest Airthings cloud sample right now.",
                        "kind": "action",
                    }
                ],
                "dashboard": {
                    "allowed_widgets": ["stat", "line-chart"],
                    "default_widget": "stat",
                    "recommended_widgets": ["stat"],
                },
                "metadata": {
                    "device_model": entry.get("device_model"),
                },
            }
        )
    return entities


@router.get("/contract")
async def runtime_contract() -> dict[str, Any]:
    endpoints = dict(manifest.get("api", {}).get("endpoints", {}))
    return {
        "integration_id": INTEGRATION_ID,
        "name": INTEGRATION_NAME,
        "version": INTEGRATION_VERSION,
        "kind": manifest.get("kind", "integration"),
        "endpoints": {
            key: endpoints[key]
            for key in (
                "health",
                "entities",
                "events",
                "command",
                "state",
                "config",
                "config_sync",
            )
        },
        "required": [
            "health",
            "entities",
            "events",
            "command",
            "state",
            "config",
            "config_sync",
        ],
    }


@router.get("/health")
async def health() -> RuntimeHealthResponse:
    return starter.health_response(
        metadata={
            "active_configs": len(registry.ids()),
            "poll_task_count": len(poll_tasks),
            **_latest_poll_metadata(),
        }
    )


@router.get("/diagnostics")
async def diagnostics() -> RuntimeDiagnosticsResponse:
    return starter.diagnostics_response(
        diagnostics={
            "active_config_count": len(registry.ids()),
            "recent_event_count": len(registry.recent_events),
            "poll_task_count": len(poll_tasks),
            "poll_status": {
                "read_failure_count": sum(
                    1 for status in poll_status.values() if status.get("last_poll_error")
                ),
                **_latest_poll_metadata(),
            },
        }
    )


@router.get("/ui")
@router.get("/ui-config")
async def ui_config() -> dict[str, Any]:
    return {
        "schema": {
            "title": "Airthings Consumer Cloud Setup",
            "description": "Connect PiPhi to an Airthings consumer account device using your Airthings Consumer API client credentials.",
            "type": "object",
            "required": ["client_id", "client_secret", "account_id", "device_ref"],
            "properties": {
                "client_id": {
                    "type": "string",
                    "title": "Client ID",
                    "description": "Client id from the Airthings dashboard integrations page.",
                    "writeOnly": True,
                },
                "client_secret": {
                    "type": "string",
                    "title": "Client Secret",
                    "description": "Client secret from the Airthings dashboard integrations page.",
                    "writeOnly": True,
                },
                "account_id": {
                    "type": "string",
                    "title": "Account ID",
                    "description": "Explicit consumer account ID shown by the Airthings API; PiPhi never chooses the first account.",
                    "writeOnly": True,
                },
                "device_ref": {
                    "type": "string",
                    "title": "Device",
                    "description": "Privacy-safe device reference returned by discovery.",
                },
                "device_name": {
                    "type": "string",
                    "title": "Display Name",
                },
                "device_model": {
                    "type": "string",
                    "title": "Device Model",
                },
                "poll_interval_seconds": {
                    "type": "integer",
                    "title": "Poll Interval Seconds",
                    "default": DEFAULT_POLL_INTERVAL_SECONDS,
                    "minimum": MIN_POLL_INTERVAL_SECONDS,
                },
            },
        },
        "uiSchema": {
            "client_id": {
                "ui:widget": "password",
            },
            "client_secret": {
                "ui:widget": "password",
            },
            "account_id": {
                "ui:widget": "password",
            },
            "poll_interval_seconds": {
                "help": "Airthings cloud samples are typically updated every 5 minutes. PiPhi enforces Home Assistant's 6-minute minimum cadence.",
            },
        },
        "repair": {
            "mode": "transactional_reconfigure",
            "preserve_fields": ["device_ref"],
            "replace_fields": ["client_id", "client_secret", "account_id"],
            "instructions": "Replace the Airthings API credentials, keep the selected device, and submit. The working configuration remains active unless the replacement validates.",
        },
    }


@router.get("/discover", response_model=IntegrationDiscoveryResponse)
@router.post("/discover", response_model=IntegrationDiscoveryResponse)
async def discover(
    request: Request,
    payload: IntegrationDiscoveryRequest | None = None,
) -> IntegrationDiscoveryResponse:
    inputs = await _extract_discovery_inputs(request, payload)
    client_id = str(inputs.get("client_id") or "").strip()
    client_secret = str(inputs.get("client_secret") or "").strip()
    account_id = str(inputs.get("account_id") or "").strip()
    if not client_id or not client_secret or not account_id:
        raise HTTPException(status_code=400, detail="Discovery requires client_id, client_secret, and an explicit account_id.")
    logger.info(
        "airthings_discovery_started filtered=%s",
        bool(str(inputs.get("device_ref") or "").strip()),
    )
    try:
        devices = await _discover_devices(
            client_id=client_id,
            client_secret=client_secret,
            account_id=account_id,
            device_ref=str(inputs.get("device_ref") or "").strip() or None,
        )
    except AirthingsCloudError as exc:
        _raise_http_for_cloud_error(exc)
    return build_discovery_response(devices)


@router.post("/config")
async def config(payload: AirthingsCloudConfig) -> RuntimeConfigApplyResponse:
    logger.info("airthings_config_request_received %s", _config_log_label(payload))
    entry = await apply_config(payload)
    return build_config_apply_response(
        config_id=_config_id(payload),
        container_id=entry.get("container_id"),
        metadata={
            "device_ref": entry["device_ref"],
            "device_model": entry.get("device_model"),
        },
    )


async def apply_runtime_config_snapshot(payload: RuntimeConfigSnapshot) -> RuntimeConfigSyncResponse:
    check_snapshot_scope(payload)
    logger.info(
        "airthings_config_sync_started container_id=%s generation=%s incoming_configs=%s reason=%s",
        payload.container_id,
        payload.generation,
        len(payload.configs),
        payload.reason or "unknown",
    )
    typed_snapshot = payload.model_copy(
        update={
            "configs": validate_typed_configs(
                [
                    config.model_dump() if hasattr(config, "model_dump") else config
                    for config in payload.configs
                ],
                AirthingsCloudConfig,
            ),
        }
    )
    result = await config_sync.apply_snapshot(
        snapshot=typed_snapshot,
        active_config_ids=registry.ids(),
        apply_config=apply_config,
        remove_config=remove_config,
        get_active_config_ids=registry.ids,
    )
    logger.info(
        "airthings_config_sync_completed container_id=%s generation=%s applied=%s removed=%s active=%s status=%s",
        payload.container_id,
        payload.generation,
        result.applied,
        result.removed,
        result.active_config_ids,
        result.status,
    )
    return result


@router.post("/configs/sync")
@router.post("/config/sync")
async def configs_sync(payload: ScopedSnapshot) -> RuntimeConfigSyncResponse:
    return await apply_runtime_config_snapshot(payload)


@router.post("/deconfigure")
async def deconfigure(payload: DeconfigurePayload) -> RuntimeConfigRemoveResponse:
    config_id = str(payload.config.get("config_id") or payload.config.get("id") or "").strip()
    if not config_id:
        raise HTTPException(status_code=400, detail="config_id is required.")
    removed = await remove_config(config_id)
    logger.info("airthings_deconfigure_request_completed config_id=%s removed=%s", config_id, removed)
    return build_config_remove_response(config_id=config_id, removed=removed)


@router.get("/entities")
async def entities() -> dict[str, Any]:
    return starter.entities_response(entities=_build_entities_payload()).model_dump()


@router.get("/state")
async def state(
    refresh: bool = Query(default=False),
    refresh_request_id: str | None = Query(default=None),
) -> dict[str, Any]:
    try:
        return await starter.state.response(
            refresh=refresh,
            refresh_request_id=refresh_request_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/events", response_model=IntegrationEventListResponse)
async def events() -> IntegrationEventListResponse:
    return build_event_list_response(redact_sensitive(registry.recent_events))


@router.post("/command")
async def command(payload: IntegrationCommandRequest, request: Request) -> dict[str, Any]:
    logger.info(
        "airthings_command_received command=%s device_id=%s entity_id=%s",
        payload.command,
        payload.device_id,
        payload.entity_id,
    )
    if any(key != "config_id" for key in payload.args):
        raise HTTPException(
            status_code=400,
            detail="Refresh accepts only the config_id argument.",
        )
    config_id = str(payload.args.get("config_id") or "").strip()
    if not config_id and payload.entity_id and payload.entity_id.startswith("device:"):
        config_id = payload.entity_id.split(":", 1)[1]
    if not config_id and payload.device_id:
        matching_config_ids = [
            candidate_id
            for candidate_id, entry in registry.entries.items()
            if str(entry.get("device_ref")) == str(payload.device_id)
        ]
        if len(matching_config_ids) > 1:
            raise HTTPException(
                status_code=409,
                detail=(
                    "device_id matches multiple configurations; provide config_id "
                    "or an exact device entity_id"
                ),
            )
        if matching_config_ids:
            config_id = matching_config_ids[0]
    if not config_id:
        raise HTTPException(status_code=400, detail="Command must include config_id, entity_id, or device_id.")
    if payload.command != "refresh":
        raise HTTPException(status_code=400, detail=f"Unsupported command: {payload.command}")
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    generation = entry["entry_generation"]
    result = await dispatch_automation_action_from_fastapi(
        automation_registry,
        request,
        {
            **payload.model_dump(mode="python"),
            "config_id": config_id,
            "entry_generation": generation,
        },
    )
    _require_current_entry(entry)
    if (
        result.replayed
        and result.metadata.get("delivery_status") != "ambiguous"
        and result.metadata.get("entry_generation") != generation
    ):
        # A terminal receipt cannot authorize a new read or replay old state.
        raise _ConfigSuperseded()
    if not result.ok:
        raise HTTPException(
            status_code=int(result.metadata.get("status_code") or 503),
            detail=result.error,
        )
    logger.info(
        "airthings_command_completed command=%s config_id=%s sampled_at=%s",
        payload.command,
        config_id,
        result.result.get("sampled_at"),
    )
    return {**result.result, "replayed": result.replayed}
