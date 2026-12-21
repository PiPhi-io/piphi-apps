from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import schedule_telemetry_delivery

from .clock import SystemClock
from .schemas import DeviceConfig
from .solaredge_client import (
    MonitoringApiClient,
    SolarEdgeAuthenticationError,
    SolarEdgeClient,
    SolarEdgeRateLimitError,
    SolarEdgeReading,
    SolarEdgePermissionError,
    SolarEdgeRequestError,
    power_is_current,
    validate_power,
)
from .statistics import counter_delta

LIVE_METRICS = (
    "production_power_w", "consumption_power_w", "grid_power_w",
    "battery_power_w", "battery_soc_percent",
)
SUMMARY_METRICS = (
    "today_energy_kwh",
)
TELEMETRY_UNITS = {
    "production_power_w": "W", "consumption_power_w": "W", "grid_power_w": "W",
    "battery_power_w": "W", "battery_soc_percent": "%",
    "today_energy_kwh": "kWh",
}


def stable_device_id(site_id: int, device_type: str, serial_number: str) -> str:
    material = f"{site_id}\0{device_type}\0{serial_number}".encode()
    return "solaredge-device-" + sha256(material).hexdigest()[:20]


def _summary_fingerprint(reading: SolarEdgeReading) -> tuple[Any, ...] | None:
    values = tuple(getattr(reading, name) for name in SUMMARY_METRICS)
    return (reading.last_update, *values) if any(value is not None for value in values) else None


@dataclass(slots=True)
class ActiveSession:
    config: DeviceConfig
    client: SolarEdgeClient
    entry: dict[str, Any]
    last_summary_poll: float = 0.0
    last_summary_fingerprint: tuple[Any, ...] | None = None
    failure_count: int = 0
    retry_after_seconds: float | None = None
    previous_today_energy_kwh: float | None = None


class SolarEdgeRuntimeService:
    """Own bounded independent V2 site sessions with transactional replacement."""

    def __init__(
        self,
        *,
        registry: Any,
        runtime: Any,
        telemetry: Any,
        client_factory: Callable[[], SolarEdgeClient] = MonitoringApiClient,
        clock: Any | None = None,
    ) -> None:
        self.registry = registry
        self.runtime = runtime
        self.telemetry = telemetry
        self.client_factory = client_factory
        self.clock = clock or SystemClock()
        self._active: dict[str, ActiveSession] = {}
        self._poll_tasks: dict[str, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()
        self.poll_status: dict[str, dict[str, Any]] = {}

    @property
    def active_config_ids(self) -> list[str]:
        return sorted(self._active)

    @property
    def active_config_id(self) -> str | None:
        return self.active_config_ids[0] if len(self._active) == 1 else None

    async def configure(
        self,
        config: DeviceConfig,
        entry: dict[str, Any],
        *,
        last_summary_fingerprint: tuple[Any, ...] | None = None,
        before_activate: Callable[[DeviceConfig, tuple[Any, ...] | None], None] | None = None,
    ) -> None:
        config_id = str(entry["config_id"])
        async with self._lock:
            duplicate = next(
                (cid for cid, session in self._active.items() if cid != config_id and session.config.site_id == config.site_id),
                None,
            )
            if duplicate is not None:
                raise HTTPException(status_code=409, detail={
                    "error": "duplicate_site", "message": "This SolarEdge site is already configured.",
                })
            current = self._active.get(config_id)
            if current and current.config.refresh_token == config.refresh_token:
                if (current.config.site_id, current.config.container_id) != (config.site_id, config.container_id):
                    raise SolarEdgeAuthenticationError("SolarEdge grant scope changed.")
                # Retain the client-owned token pair and expiry, including any rotation.
                if before_activate is not None:
                    updated = current.config.model_copy(update={
                        "alias": config.alias,
                        "poll_interval_seconds": config.poll_interval_seconds,
                        "summary_interval_seconds": config.summary_interval_seconds,
                    })
                    before_activate(updated, current.last_summary_fingerprint)
                current.config.alias = config.alias
                current.config.poll_interval_seconds = config.poll_interval_seconds
                current.config.summary_interval_seconds = config.summary_interval_seconds
                current.entry = entry
                return

            # Validate and obtain the first snapshot before mutating the working session.
            candidate = self.client_factory()
            config = config.model_copy(deep=True)
            try:
                await candidate.authenticate(config)
                reading = await candidate.read(include_summary=True)
                validate_power(reading, self.clock.now())
                # Keep the current poller, snapshot and credentials untouched until
                # the candidate's actual (possibly rotated) pair is durable.
                if before_activate is not None:
                    before_activate(config, _summary_fingerprint(reading) or last_summary_fingerprint)
            except Exception as exc:
                await candidate.close()
                if getattr(candidate, "uncommitted_rotation", False):
                    raise SolarEdgeAuthenticationError(
                        "SolarEdge could not retain the replacement grant; reauthorize."
                    ) from exc
                raise

            replacement = ActiveSession(config=config, client=candidate, entry=entry)
            replacement.last_summary_poll = self.clock.monotonic()
            replacement.last_summary_fingerprint = last_summary_fingerprint
            await self._stop_session_locked(config_id)
            self._active[config_id] = replacement
            self._accept_reading(replacement, reading, include_summary=True)
            self._poll_tasks[config_id] = asyncio.create_task(
                self._poll_loop(config_id, replacement), name=f"solaredge-poller-{config_id}"
            )

    async def refresh(self, config_id: str | None = None, *, force_summary: bool = True) -> dict[str, Any]:
        async with self._lock:
            target = config_id or self.active_config_id
            if target is None or target not in self._active:
                raise HTTPException(status_code=409, detail="SolarEdge target is not configured")
            return await self._refresh_locked(target, force_summary=force_summary)

    async def remove(self, config_id: str) -> bool:
        async with self._lock:
            if config_id not in self._active:
                return False
            await self._stop_session_locked(config_id)
            self.poll_status.pop(config_id, None)
            return True

    async def close(self) -> None:
        async with self._lock:
            for config_id in list(self._active):
                await self._stop_session_locked(config_id)

    def freshness_summary(self) -> dict[str, Any]:
        statuses = list(self.poll_status.values())
        now = self.clock.now()
        return {
            "last_polled_at": _latest(statuses, "last_polled_at"),
            "last_sample_recorded_at": _latest(statuses, "last_sample_recorded_at"),
            "last_core_heartbeat_at": _latest(statuses, "last_core_heartbeat_at"),
            "read_failure_count": sum(int(item.get("read_failure_count", 0)) for item in statuses),
            "stale_config_count": sum(
                bool(item.get("stale")) or not power_is_current(item.get("source_observed_at"), now)
                for item in statuses
            ),
        }

    async def _stop_session_locked(self, config_id: str) -> None:
        task = self._poll_tasks.pop(config_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        session = self._active.pop(config_id, None)
        if session is not None:
            await session.client.close()

    async def _poll_loop(self, config_id: str, active: ActiveSession) -> None:
        while self._active.get(config_id) is active:
            backoff = active.config.poll_interval_seconds * (2 ** min(active.failure_count, 5))
            delay = min(active.retry_after_seconds or backoff, 3600)
            await self.clock.sleep(delay)
            try:
                async with self._lock:
                    if self._active.get(config_id) is not active:
                        return
                    await self._refresh_locked(config_id, force_summary=False)
            except asyncio.CancelledError:
                raise
            except Exception:
                continue

    async def _refresh_locked(self, config_id: str, *, force_summary: bool) -> dict[str, Any]:
        active = self._active[config_id]
        include_summary = force_summary or (
            self.clock.monotonic() - active.last_summary_poll >= active.config.summary_interval_seconds
        )
        try:
            reading = await active.client.read(include_summary=include_summary)
            validate_power(reading, self.clock.now())
        except Exception as exc:
            active.failure_count += 1
            active.retry_after_seconds = exc.retry_after_seconds if isinstance(exc, SolarEdgeRateLimitError) else None
            self._record_read_failure(active, exc)
            raise
        active.failure_count = 0
        active.retry_after_seconds = None
        if include_summary:
            active.last_summary_poll = self.clock.monotonic()
        return self._accept_reading(active, reading, include_summary=include_summary)

    def _accept_reading(self, active: ActiveSession, reading: SolarEdgeReading, *, include_summary: bool) -> dict[str, Any]:
        polled_at = self.clock.now().astimezone(dt.timezone.utc).isoformat()
        config_id, device_id = str(active.entry["config_id"]), str(active.entry["device_id"])
        previous = self.registry.state_snapshots.get(config_id, {}).get("state", {})
        active.entry["devices"] = [
            {
                "device_id": stable_device_id(reading.site_id, device.device_type, device.serial_number),
                "device_type": device.device_type,
                "model": device.model,
            }
            for device in reading.devices
        ]
        state = {
            **previous,
            **reading_to_state(reading, polled_at=polled_at),
            "summary_refreshed": include_summary,
        }
        if reading.today_energy_kwh is not None:
            delta, reset = counter_delta(active.previous_today_energy_kwh, reading.today_energy_kwh)
            state["today_energy_delta_kwh"] = delta
            state["today_energy_reset"] = reset
            active.previous_today_energy_kwh = reading.today_energy_kwh
        self.registry.update_state(config_id, state, device_id=device_id)
        self._update_poll_status(
            config_id, last_polled_at=polled_at, last_error=None, stale=False,
            source_observed_at=state["source_observed_at"],
            partial_failures=list(reading.partial_failures),
        )
        live = _present_metrics(state, LIVE_METRICS)
        self._schedule_delivery(active, metrics={"connected": True, "read_failed": False, **live}, units=_units_for(live), timestamp=state["source_observed_at"], heartbeat=True)
        if include_summary:
            summary = _present_metrics(state, SUMMARY_METRICS)
            fingerprint = _summary_fingerprint(reading)
            if summary and fingerprint != active.last_summary_fingerprint:
                active.last_summary_fingerprint = fingerprint
                self._schedule_delivery(
                    active, metrics=summary, units=_units_for(summary),
                    timestamp=state["source_observed_at"], sample=True,
                )
                self._update_poll_status(config_id, last_sample_recorded_at=polled_at)
        return state

    def _record_read_failure(self, active: ActiveSession, exc: Exception) -> None:
        config_id, device_id = str(active.entry["config_id"]), str(active.entry["device_id"])
        failed_at = self.clock.now().astimezone(dt.timezone.utc).isoformat()
        previous = self.registry.state_snapshots.get(config_id, {}).get("state", {})
        error_class = _error_class(exc)
        state = {
            **previous, "connected": False, "available": False, "stale": True,
            "read_failed": True, "last_error": error_class, "error_class": error_class,
            "reauth_required": isinstance(exc, SolarEdgeAuthenticationError),
            "last_poll_failed_at": failed_at, "last_polled_at": failed_at,
        }
        self.registry.update_state(config_id, state, device_id=device_id)
        current = self.poll_status.get(config_id, {})
        self._update_poll_status(
            config_id, last_polled_at=failed_at, last_error=error_class, stale=True,
            read_failure_count=int(current.get("read_failure_count", 0)) + 1,
        )
        self._schedule_delivery(active, metrics={"connected": False, "read_failed": True}, units={}, timestamp=failed_at, heartbeat=True)

    def _schedule_delivery(
        self, active: ActiveSession, *, metrics: dict[str, Any], units: dict[str, str],
        timestamp: str, heartbeat: bool = False, sample: bool = False,
    ) -> None:
        config_id, device_id = str(active.entry["config_id"]), str(active.entry["device_id"])

        def on_failure(reason: Any, _context: dict[str, Any]) -> None:
            self._update_poll_status(config_id, last_core_delivery_error=type(reason).__name__)

        task = schedule_telemetry_delivery(
            process_state=self.runtime.process_state, telemetry_client=self.telemetry,
            auth_context=self.runtime.auth, config_id=config_id, device_id=device_id,
            container_id=active.entry.get("container_id"), metrics=metrics, units=units,
            timestamp=timestamp, on_skipped=on_failure, on_error=on_failure,
        )
        if hasattr(task, "add_done_callback"):
            def completed(future: asyncio.Future[bool]) -> None:
                try:
                    delivered = future.result()
                except Exception as exc:
                    on_failure(exc, {})
                    return
                if delivered:
                    updates: dict[str, Any] = {"last_core_delivery_error": None}
                    if heartbeat:
                        updates["last_core_heartbeat_at"] = timestamp
                    if sample:
                        updates["last_sample_delivered_at"] = timestamp
                    self._update_poll_status(config_id, **updates)
            task.add_done_callback(completed)

    def _update_poll_status(self, config_id: str, **updates: Any) -> None:
        self.poll_status[config_id] = {**self.poll_status.get(config_id, {}), **updates}


def _present_metrics(state: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {name: state[name] for name in names if isinstance(state.get(name), (bool, int, float))}


def _units_for(metrics: dict[str, Any]) -> dict[str, str]:
    return {name: TELEMETRY_UNITS[name] for name in metrics if name in TELEMETRY_UNITS}


def _latest(statuses: list[dict[str, Any]], key: str) -> str | None:
    values = sorted(str(status[key]) for status in statuses if status.get(key))
    return values[-1] if values else None


def reading_to_state(reading: SolarEdgeReading, *, polled_at: str | None = None) -> dict[str, Any]:
    fetched_at = polled_at or dt.datetime.now(dt.timezone.utc).isoformat()
    return {
        "connected": True, "available": True, "stale": False,
        "read_failed": False, "last_error": None, "error_class": None,
        "reauth_required": False, "last_polled_at": fetched_at, "fetched_at": fetched_at,
        "last_success_at": fetched_at, "source_observed_at": _source_timestamp(reading.last_update),
        "source_interval_seconds": reading.source_interval_seconds, "timezone": reading.timezone,
        "site_id": reading.site_id, "site_name": reading.site_name, "site_status": reading.site_status,
        "production_power_w": reading.production_power_w, "consumption_power_w": reading.consumption_power_w,
        "grid_power_w": reading.grid_power_w, "battery_power_w": reading.battery_power_w,
        "battery_soc_percent": reading.battery_soc_percent, "today_energy_kwh": reading.today_energy_kwh,
        "month_energy_kwh": reading.month_energy_kwh, "year_energy_kwh": reading.year_energy_kwh,
        "lifetime_energy_kwh": reading.lifetime_energy_kwh, "lifetime_revenue": reading.lifetime_revenue,
        "partial_failures": list(reading.partial_failures),
    }


def _source_timestamp(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(dt.timezone.utc).isoformat()


def _error_class(exc: Exception) -> str:
    if isinstance(exc, SolarEdgeAuthenticationError):
        return "authentication"
    if isinstance(exc, SolarEdgeRateLimitError):
        return "rate_limit"
    if isinstance(exc, (SolarEdgePermissionError, SolarEdgeRequestError)):
        return "caller_error"
    return "transient_outage"
