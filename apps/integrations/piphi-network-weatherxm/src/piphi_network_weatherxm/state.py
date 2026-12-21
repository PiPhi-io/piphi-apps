from __future__ import annotations

import asyncio
import logging
from contextlib import nullcontext
from copy import copy
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException

from piphi_runtime_kit_python import (
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    schedule_telemetry_delivery,
)

from .contract import CAPABILITIES, COMMANDS
from .runtime_auth import managed_scope
from .schemas import DeviceConfig, ScopedSnapshot
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION, require_mobile_endpoint
from .weatherxm import (
    DEFAULT_WEATHERXM_BASE_URL,
    WEATHER_CAPABILITIES,
    WeatherXMClient,
    WeatherXMError,
    WeatherXMReading,
    device_display_name,
    has_credentials,
    resolve_station_id,
    validate_metrics,
)

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
config_sync = starter.config_sync

capabilities = CAPABILITIES
commands = COMMANDS
API_STANDING = "unofficial_unsupported_mobile_account_api"
PRODUCTION_PUBLICATION_ALLOWED = False
MAX_SOURCE_AGE_SECONDS = 1800
_clients: dict[str, WeatherXMClient] = {}
_poll_tasks: dict[str, asyncio.Task[None]] = {}
_revision = 0
_pending: dict[str, object] = {}
_snapshot_lock = asyncio.Lock()
Retired = tuple[asyncio.Task[None] | None, WeatherXMClient | None]


def inventory_revision() -> int:
    return _revision


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=managed_scope()[2] or INTEGRATION_ID)
    station_id = resolve_station_id(config)
    return {
        **identity,
        "host": station_id,
        "station_id": station_id,
        "alias": config.alias or station_id or "WeatherXM Station",
        "base_url": config.base_url or DEFAULT_WEATHERXM_BASE_URL,
        "config": config.model_dump(exclude={"api_token", "username", "password"}),
        "poll_interval_seconds": config.poll_interval_seconds,
        "api_standing": API_STANDING,
        "production_publication_allowed": PRODUCTION_PUBLICATION_ALLOWED,
    }


def append_runtime_event(
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
    target=None,
) -> dict[str, Any]:
    event = build_local_event_record(
        event_type=event_type,
        device=device,
        payload=payload or {},
        source=INTEGRATION_ID,
        severity="info",
    )
    (registry if target is None else target).append_event(event)
    return event


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    return entry


def _check_owned_scope(entry: dict[str, Any]) -> None:
    container, _, installed = managed_scope()
    if (entry.get("container_id") not in (None, container)
            or entry.get("integration_id") not in (None, installed or INTEGRATION_ID)):
        raise HTTPException(403, "Configuration belongs to another runtime")


def _validate_owner(config: DeviceConfig) -> None:
    # Restored or copied models may have bypassed Pydantic field validation.
    require_mobile_endpoint(config.base_url)
    require_mobile_endpoint((config.model_extra or {}).get("baseUrl"))
    current = registry.get(config.id)
    if current:
        _check_owned_scope(current)
    if current and current.get("station_id") != config.station_id:
        raise HTTPException(status_code=409, detail="station_id is immutable; create a new configuration")
    if current and config.id in _clients and not has_credentials(config):
        raise HTTPException(status_code=400, detail="credentials are required to replace an active configuration")


def _check_station(config: DeviceConfig) -> None:
    if any(
        other.get("station_id") == config.station_id and other.get("config_id") != config.id
        for other in registry.entries.values()
    ):
        raise HTTPException(status_code=409, detail="station_id is already configured")


async def _probe(config: DeviceConfig, candidates: dict[str, WeatherXMClient]) -> WeatherXMReading | None:
    if not has_credentials(config):
        return None
    candidate = WeatherXMClient(
        api_token=config.api_token, username=config.username, password=config.password, base_url=config.base_url,
    )
    candidates[config.id] = candidate
    try:
        return await _read_provider(candidate, make_entry(config))
    except Exception as exc:
        raise _setup_error(exc) from None


async def apply_config(config: DeviceConfig) -> None:
    global _revision
    _validate_owner(config)
    _check_station(config)
    scope = managed_scope()
    _revision += 1
    intent = _pending[config.id] = object()
    candidates: dict[str, WeatherXMClient] = {}
    retired: list[Retired] = []
    try:
        reading = await _probe(config, candidates)
        if _pending.get(config.id) is not intent or scope != managed_scope():
            raise HTTPException(409, "Configuration superseded")
        _check_station(config)
        batch = _Publication()
        _stage_install(config, reading, batch)
        batch.commit({config.id}, candidates, retired)
        _revision += 1
    finally:
        if _pending.get(config.id) is intent:
            del _pending[config.id]
        await _dispose(retired, candidates)


class _DeliveryGate:
    def __init__(self) -> None:
        self.ready = asyncio.Event()

    async def send_metrics(self, **kwargs):
        # Even an eager task factory cannot send before the whole batch commits.
        await self.ready.wait()
        return await telemetry.send_metrics(**kwargs)


class _Publication:
    """Prepare isolated registry writes and defer all externally visible work."""

    def __init__(self) -> None:
        self.registry = copy(registry)
        # Existing entries are read only. Every replacement gets a fresh entry.
        self.registry.entries = registry.entries.copy()
        self.registry.state_snapshots = registry.state_snapshots.copy()
        self.registry.recent_events = registry.recent_events.copy()
        self.deliveries: list[dict[str, Any]] = []

    def commit(self, affected: set[str], candidates: dict[str, WeatherXMClient],
               retired: list[Retired], *, generation: int | None = None) -> None:
        pollers: dict[str, asyncio.Task[None]] = {}
        sends = []
        gate = _DeliveryGate()
        try:
            for key in candidates:
                coro = _poll_entry(key, gate.ready)
                try:
                    pollers[key] = asyncio.create_task(coro, name=f"weatherxm-poll-{key}")
                except BaseException:
                    coro.close()
                    raise
            for delivery in self.deliveries:
                task = schedule_telemetry_delivery(telemetry_client=gate, **delivery)
                if task is not None:
                    sends.append(task)
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise asyncio.CancelledError
        except BaseException:
            for task in (*pollers.values(), *sends):
                task.cancel()
            raise

        # No awaits or fallible sink calls between detaching and releasing work.
        retired.extend(_detach(key) for key in affected)
        registry.entries = self.registry.entries
        registry.state_snapshots = self.registry.state_snapshots
        registry.recent_events = self.registry.recent_events
        _clients.update(candidates)
        candidates.clear()
        _poll_tasks.update(pollers)
        if generation is not None:
            runtime.process_state.current_generation = generation
        gate.ready.set()


def _stage_install(config: DeviceConfig, reading: WeatherXMReading | None, batch: _Publication) -> None:
    entry = make_entry(config)
    current = registry.get(config.id)
    state = {
        "connected": False,
        "available": False,
        "stale": True,
        "station_id": entry["station_id"],
        "alias": entry["alias"],
        "base_url": entry["base_url"],
        "config_id": entry["config_id"],
        "api_standing": API_STANDING,
        "production_publication_allowed": PRODUCTION_PUBLICATION_ALLOWED,
    }
    if reading is not None and current:
        # Use the latest observation, including polls completed during the probe.
        for key in ("latest_state", "latest_metrics", "latest_units", "last_success_at"):
            if key in current:
                entry[key] = current[key]
    batch.registry.set(config.id, entry)
    if reading is not None:
        _publish_success(entry, reading, batch=batch)
    else:
        state["reason"] = "missing_weatherxm_credentials"
        batch.registry.update_state(config.id, state, device_id=entry["device_id"])
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {
            "station_id": entry["station_id"],
            "alias": entry["alias"],
            "base_url": entry["base_url"],
            "live_api_skipped": not has_credentials(config),
        },
        batch.registry,
    )


async def remove_config(config_id: str) -> bool:
    global _revision
    current = registry.get(config_id)
    if current:
        _check_owned_scope(current)
    _revision += 1
    _pending.pop(config_id, None)
    retired: list[Retired] = []
    batch = _Publication()
    removed = _remove_entry(config_id, batch)
    batch.commit({config_id}, {}, retired)
    await _dispose(retired, {})
    return removed


def _remove_entry(config_id: str, batch: _Publication) -> bool:
    entry = batch.registry.remove(config_id)
    if entry is None:
        return False
    append_runtime_event(
        "runtime.config.removed",
        entry,
        {"host": entry.get("host"), "alias": entry.get("alias")},
        batch.registry,
    )
    return True


async def reconcile_snapshot(snapshot: ScopedSnapshot, *, baseline: int | None = None):
    """Stage all reads before the kit's non-yielding removal/install/ack phase."""
    global _revision
    scope = managed_scope()
    # Live syncs serialize generation decisions. Startup is speculative and
    # must yield to a live request even while a provider probe is outstanding.
    async with (_snapshot_lock if baseline is None else nullcontext()):
        if scope != managed_scope() or not all(scope[:2]) or scope[0] != snapshot.container_id:
            raise HTTPException(403, "Invalid snapshot scope")
        if baseline is not None and (baseline != _revision or _pending or _snapshot_lock.locked()):
            raise HTTPException(409, "Restore superseded")
        if config_sync.is_stale(snapshot):
            return config_sync.build_stale_response(snapshot=snapshot, active_config_ids=registry.ids())
        authoritative_empty = baseline is not None and not snapshot.configs
        if (not authoritative_empty and snapshot.generation is None
                and config_sync.get_current_generation() is not None):
            raise HTTPException(409, "An unversioned inventory cannot replace a versioned one")
        for entry in registry.entries.values():
            _check_owned_scope(entry)
        configs = [c.model_copy(update={"container_id": scope[0]}) for c in snapshot.configs]
        if len({c.id for c in configs}) != len(configs) or len({c.station_id for c in configs}) != len(configs):
            raise HTTPException(422, "Duplicate configuration or station")
        for config in configs:
            _validate_owner(config)
        _revision += 1
        revision = _revision
        candidates: dict[str, WeatherXMClient] = {}
        readings: dict[str, WeatherXMReading | None] = {}
        retired: list[Retired] = []

        async def install(config: DeviceConfig) -> None:
            _stage_install(config, readings[config.id], batch)

        async def remove(config_id: str) -> bool:
            return _remove_entry(config_id, batch)

        try:
            for config in configs:
                readings[config.id] = await _probe(config, candidates)
                if _revision != revision or scope != managed_scope():
                    raise HTTPException(409, "Snapshot superseded")
            batch = _Publication()
            coordinator = copy(config_sync)
            coordinator.process_state = copy(config_sync.process_state)
            response = await coordinator.apply_snapshot(
                snapshot=snapshot.model_copy(update={"configs": configs}),
                active_config_ids=registry.ids(), apply_config=install, remove_config=remove,
                get_active_config_ids=batch.registry.ids,
            )
            if _revision != revision or scope != managed_scope():
                raise HTTPException(409, "Snapshot not committed")
            expected = set(readings)
            if (response.status != "synced" or set(response.applied) != expected
                    or set(response.active_config_ids) != expected or set(batch.registry.ids()) != expected
                    or response.generation != coordinator.get_current_generation()
                    or (snapshot.generation is not None and response.generation != snapshot.generation)):
                raise RuntimeError("Incomplete configuration acknowledgement")
            batch.commit(set(registry.ids()) | set(candidates), candidates, retired,
                         generation=coordinator.get_current_generation())
            _pending.clear()
            return response
        finally:
            await _dispose(retired, candidates)


async def refresh_entry(entry: dict[str, Any]) -> dict[str, Any]:
    if registry.get(entry["config_id"]) is not entry:
        return {"connected": False, "available": False, "stale": True}
    _check_owned_scope(entry)
    scope = managed_scope()
    station_id = str(entry["station_id"])
    client = _clients.get(entry["config_id"])
    if client is None:
        state = {
            "connected": False,
            "available": False,
            "stale": True,
            "station_id": station_id,
            "reason": "missing_weatherxm_credentials",
            "api_standing": API_STANDING,
            "production_publication_allowed": PRODUCTION_PUBLICATION_ALLOWED,
        }
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        return state

    category = "outage"
    try:
        reading = await _read_provider(client, entry)
        if (registry.get(entry["config_id"]) is not entry or scope != managed_scope()
                or _clients.get(entry["config_id"]) is not client):
            return {"connected": False, "available": False, "stale": True}
        category = "publication"
        return _publish_success(entry, reading)
    except Exception as exc:
        if (registry.get(entry["config_id"]) is not entry or scope != managed_scope()
                or _clients.get(entry["config_id"]) is not client):
            return {"connected": False, "available": False, "stale": True}
        if isinstance(exc, WeatherXMError):
            category = exc.category
        first_failure = int(entry.get("consecutive_failures", 0)) == 0
        previous = dict(entry.get("latest_state") or {})
        state = {
            **previous,
            "connected": False,
            "available": False,
            "stale": True,
            "station_id": station_id,
            "error_class": category,
            "last_success_at": entry.get("last_success_at"),
            "api_standing": API_STANDING,
            "production_publication_allowed": PRODUCTION_PUBLICATION_ALLOWED,
        }
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        entry["consecutive_failures"] = int(entry.get("consecutive_failures", 0)) + 1
        if first_failure:
            append_runtime_event("weatherxm.unavailable", entry, {"error_class": category})
        return state


async def _read_provider(client: WeatherXMClient, entry: dict[str, Any]):
    reading = await client.latest_reading(str(entry["station_id"]))
    resolved_station_id = str(reading.device.get("id") or "")
    if resolved_station_id != entry["station_id"]:
        raise WeatherXMError("identity_mismatch")
    validate_metrics(reading.metrics)
    if reading.observed_at > reading.fetched_at:
        raise WeatherXMError("provider_contract")
    if not any(key in reading.metrics for key, _ in WEATHER_CAPABILITIES.values()):
        raise WeatherXMError("provider_contract")
    return reading


def _publish_success(entry: dict[str, Any], reading: WeatherXMReading, *,
                     fetched_at: datetime | None = None, batch: _Publication | None = None) -> dict[str, Any]:
    target = registry if batch is None else batch.registry
    fetched_at = fetched_at or reading.fetched_at
    resolved_station_id = str(reading.device["id"])
    source_age = (fetched_at - reading.observed_at).total_seconds()
    if source_age < 0 or reading.observed_at > reading.fetched_at:
        raise WeatherXMError("provider_contract")
    weather = {key: reading.metrics[key] for key, _ in WEATHER_CAPABILITIES.values() if key in reading.metrics}
    units = {key: unit for key, unit in WEATHER_CAPABILITIES.values() if key in weather}
    previous = entry.get("latest_state") or {}
    previous_source = previous.get("source_observed_at")
    previous_time = datetime.fromisoformat(previous_source) if previous_source else None
    regressed = previous_time is not None and reading.observed_at < previous_time
    conflict = previous_time == reading.observed_at and any(
        previous.get(key) != weather.get(key) for key, _ in WEATHER_CAPABILITIES.values()
    )
    stale = source_age > MAX_SOURCE_AGE_SECONDS or regressed or conflict
    state = {
        **weather,
        "connected": True,
        "available": not stale,
        "stale": stale,
        "station_id": resolved_station_id,
        "latest_timestamp": reading.latest_timestamp,
        "name": device_display_name(reading.device, entry["alias"]),
        "relation": reading.device.get("relation"),
        "timezone": reading.device.get("timezone"),
        "api_latency_ms": reading.latency_ms,
        "source_observed_at": reading.observed_at.isoformat(),
        "source_age_seconds": int(source_age),
        "fetched_at": fetched_at.isoformat(),
        "last_success_at": entry.get("last_success_at") if stale else fetched_at.isoformat(),
        "api_standing": API_STANDING,
        "production_publication_allowed": PRODUCTION_PUBLICATION_ALLOWED,
    }
    if reading.qod_score is not None:
        state["qod_score"] = reading.qod_score
    recovered = int(entry.get("consecutive_failures", 0)) > 0
    if stale:
        if previous_time:
            # Keep values, timestamps and age tied to the retained observation.
            state = {
                **previous,
                "connected": True,
                "available": False,
                "stale": True,
                "source_age_seconds": max(0, int((fetched_at - previous_time).total_seconds())),
            }
        state["error_class"] = (
            "observation_conflict" if conflict else "observation_regressed" if regressed else "stale_observation"
        )
        target.update_state(entry["config_id"], state, device_id=entry["device_id"])
        return state
    # Core delivery is local to the integration platform. Never assign a
    # weather or poll timestamp to the provider's untimed quality score.
    for metrics, batch_units, timestamp in (
        (weather, units, reading.observed_at),
        ({"connected": True, "api_latency_ms": reading.latency_ms},
         {"connected": "bool", "api_latency_ms": "ms"}, fetched_at),
    ):
        delivery = dict(
            process_state=runtime.process_state,
            auth_context=runtime.auth,
            config_id=str(entry["config_id"]),
            device_id=str(entry["device_id"]),
            container_id=entry.get("container_id"),
            metrics=metrics,
            units=batch_units,
            timestamp=timestamp.isoformat(),
        )
        if batch is None:
            schedule_telemetry_delivery(telemetry_client=telemetry, **delivery)
        else:
            batch.deliveries.append(delivery)
    append_runtime_event(
        "weatherxm.readings.refreshed",
        entry,
        {
            "station_id": resolved_station_id,
            "metric_count": len(weather),
            "latest_timestamp": reading.latest_timestamp,
        },
        target,
    )
    if recovered:
        append_runtime_event("weatherxm.recovered", entry, None, target)
    # update_state also replaces the entry's latest_state. Commit only after scheduling succeeds.
    target.update_state(entry["config_id"], state, device_id=entry["device_id"])
    entry["latest_metrics"] = weather
    entry["latest_units"] = units
    entry["last_success_at"] = fetched_at.isoformat()
    entry["consecutive_failures"] = 0
    return state


def _setup_error(exc: Exception) -> HTTPException:
    category = exc.category if isinstance(exc, WeatherXMError) else "outage"
    if category == "auth":
        return HTTPException(status_code=401, detail="WeatherXM credentials were rejected; update account credentials")
    if category in {"provider_contract", "identity_mismatch"}:
        return HTTPException(status_code=422, detail=f"WeatherXM validation failed ({category})")
    if category in {"outage", "quota"}:
        return HTTPException(status_code=503, detail=f"WeatherXM validation temporarily unavailable ({category})")
    return HTTPException(status_code=400, detail="WeatherXM configuration validation failed")


async def refresh_all_entries() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for entry in list(registry.entries.values()):
        results.append(await refresh_entry(entry))
    return results
starter.state.provide(refresh_all_entries, source=INTEGRATION_ID)


async def _poll_entry(config_id: str, ready: asyncio.Event) -> None:
    await ready.wait()
    while True:
        entry = registry.get(config_id)
        if entry is None:
            return
        failures = int(entry.get("consecutive_failures", 0))
        delay = min(int(entry["poll_interval_seconds"]) * (2 ** min(failures, 4)), 3600)
        await asyncio.sleep(delay)
        try:
            await refresh_entry(entry)
        except asyncio.CancelledError:
            raise
        except Exception:
            # A failing registry or event sink can also prevent reporting the failure.
            entry["consecutive_failures"] = failures + 1
            logging.getLogger(__name__).warning("WeatherXM poll could not publish state; retrying with backoff")


def _detach(config_id: str) -> Retired:
    task = _poll_tasks.pop(config_id, None)
    if task:
        task.cancel()
    return task, _clients.pop(config_id, None)


async def _dispose(retired: list[Retired], candidates: dict[str, WeatherXMClient]) -> None:
    async def close(task, client):
        if task:
            await asyncio.gather(task, return_exceptions=True)
        if client:
            await _close_client_safely(client)

    if retired or candidates:
        await asyncio.shield(asyncio.gather(
            *(close(*pair) for pair in retired),
            *(_close_client_safely(client) for client in candidates.values()),
        ))


async def _close_client_safely(client: WeatherXMClient) -> None:
    try:
        await client.close()
    except Exception:
        pass


async def shutdown() -> None:
    global _revision
    _revision += 1
    _pending.clear()
    await _dispose([_detach(key) for key in _poll_tasks.keys() | _clients.keys()], {})
