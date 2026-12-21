from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import schedule_event_delivery, schedule_telemetry_delivery

from .normalization import normalize_variables, stable_server_id, stable_ups_id
from .persistence import StateStore
from .protocol import AsyncNUTClient, NUTAuthenticationError, NUTReader, NUTServerSnapshot
from .schemas import DeviceConfig

EVENTS = {
    ("on_battery", True): "ups.on_battery",
    ("on_battery", False): "ups.utility_restored",
    ("low_battery", True): "ups.low_battery",
    ("low_battery", False): "ups.low_battery_cleared",
}


def _persisted_last_good(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict):
        return {}
    return {str(name): state for name, state in value.items() if isinstance(state, dict)}


def _persisted_baseline(value: Any) -> dict[str, dict[str, bool]]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, dict[str, bool]] = {}
    for name, state in value.items():
        if not isinstance(state, dict):
            continue
        if not all(isinstance(state.get(key), bool) for key in ("on_battery", "low_battery")):
            continue
        result[str(name)] = {key: state[key] for key in ("on_battery", "low_battery")}
    return result


@dataclass(slots=True)
class ActiveServer:
    config: DeviceConfig
    entry: dict[str, Any]
    client: NUTReader
    failure_count: int = 0
    last_good: dict[str, dict[str, Any]] = field(default_factory=dict)
    baseline: dict[str, dict[str, bool]] = field(default_factory=dict)
    last_success_monotonic: float = 0.0


class NUTRuntimeService:
    def __init__(self, *, registry: Any, runtime: Any, telemetry: Any, event_client: Any, record_event: Callable[..., Any], client_factory: Callable[[DeviceConfig], NUTReader] = AsyncNUTClient, store: StateStore | None = None, monotonic: Callable[[], float] = time.monotonic) -> None:
        self.registry = registry
        self.runtime = runtime
        self.telemetry = telemetry
        self.event_client = event_client
        self.record_event = record_event
        self.client_factory = client_factory
        self.store = store or StateStore()
        self.monotonic = monotonic
        self._active: dict[str, ActiveServer] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._lock = asyncio.Lock()
        self._configure_locks: dict[str, asyncio.Lock] = {}
        self.poll_status: dict[str, dict[str, Any]] = {}

    @property
    def active_config_ids(self) -> list[str]:
        return sorted(self._active)

    async def configure(self, config: DeviceConfig, entry: dict[str, Any]) -> None:
        config_id = str(entry["config_id"])
        configure_lock = self._configure_locks.setdefault(config_id, asyncio.Lock())
        async with configure_lock:
            candidate = self.client_factory(config)
            persisted = self.store.restore(config_id, entry.get("container_id"), stable_server_id(config.host, config.port))
            active = ActiveServer(
                config=config,
                entry=entry,
                client=candidate,
                last_good=_persisted_last_good(persisted.get("last_good")),
                baseline=_persisted_baseline(persisted.get("baseline")),
            )
            try:
                snapshot = await candidate.read()
            except BaseException:
                await candidate.close()
                raise
            async with self._lock:
                await self._stop(config_id)
                self.registry.set(config_id, entry)
                self._active[config_id] = active
                self._accept(active, snapshot)
                self._tasks[config_id] = asyncio.create_task(self._poll(config_id, active), name=f"nut-poller-{config_id}")

    async def refresh(self, config_id: str) -> dict[str, Any]:
        async with self._lock:
            active = self._active.get(config_id)
            if active is None:
                raise HTTPException(status_code=404, detail="NUT configuration is not active")
            try:
                snapshot = await active.client.read()
            except Exception as exc:
                self._fail(active, exc)
                raise
            return self._accept(active, snapshot)

    async def remove(self, config_id: str) -> bool:
        configure_lock = self._configure_locks.setdefault(config_id, asyncio.Lock())
        async with configure_lock:
            async with self._lock:
                if config_id not in self._active:
                    return False
                await self._stop(config_id)
                self.poll_status.pop(config_id, None)
                self.store.delete(config_id)
                return True

    async def close(self) -> None:
        async with self._lock:
            for config_id in list(self._active):
                await self._stop(config_id)

    async def _stop(self, config_id: str) -> None:
        task = self._tasks.pop(config_id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        active = self._active.pop(config_id, None)
        if active:
            await active.client.close()

    async def _poll(self, config_id: str, active: ActiveServer) -> None:
        while self._active.get(config_id) is active:
            delay = min(active.config.poll_interval_seconds * (2 ** min(active.failure_count, 4)), 300)
            await asyncio.sleep(delay)
            try:
                await self.refresh(config_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                continue

    def _accept(self, active: ActiveServer, snapshot: NUTServerSnapshot) -> dict[str, Any]:
        now = datetime.now(UTC).isoformat()
        config_id = str(active.entry["config_id"])
        server_id = stable_server_id(active.config.host, active.config.port)
        # A restored baseline can emit a transition on this very first read.
        active.entry["server_id"] = server_id
        devices: list[dict[str, Any]] = []
        server_state: dict[str, Any] = {
            "connected": True, "available": True, "stale": False, "last_success_at": now,
            "tls_active": snapshot.tls_active, "server_id": server_id, "ups_count": len(snapshot.upses), "upses": {},
        }
        current_last_good: dict[str, dict[str, Any]] = {}
        present_names = set(snapshot.upses)
        active.baseline = {name: value for name, value in active.baseline.items() if name in present_names}
        for ups_name, description in snapshot.upses.items():
            state, units, _cleaned = normalize_variables(snapshot.variables.get(ups_name, {}))
            device_id = stable_ups_id(server_id, ups_name)
            ups_state = {**state, "connected": True, "available": True, "stale": False, "freshness_timestamp": now, "ups_name": ups_name, "description": description}
            server_state["upses"][ups_name] = ups_state
            current_last_good[ups_name] = ups_state
            devices.append({"device_id": device_id, "ups_name": ups_name, "description": description, "state": ups_state})
            self._transitions(active, ups_name, device_id, ups_state)
            metrics = {key: value for key, value in ups_state.items() if isinstance(value, (bool, int, float))}
            schedule_telemetry_delivery(
                process_state=self.runtime.process_state, telemetry_client=self.telemetry, auth_context=self.runtime.auth,
                config_id=config_id, device_id=device_id, container_id=active.entry.get("container_id"), metrics=metrics, units=units, timestamp=now,
            )
        active.entry["devices"] = devices
        active.last_good = current_last_good
        active.failure_count = 0
        active.last_success_monotonic = self.monotonic()
        self.registry.update_state(config_id, server_state, device_id=server_id)
        self.poll_status[config_id] = {"connected": True, "stale": False, "last_success_at": now, "failure_count": 0, "tls_active": snapshot.tls_active}
        self._persist(config_id, active)
        return server_state

    def _fail(self, active: ActiveServer, exc: Exception) -> None:
        now = datetime.now(UTC).isoformat()
        config_id = str(active.entry["config_id"])
        active.failure_count += 1
        error = "authentication" if isinstance(exc, NUTAuthenticationError) else "connection"
        age = max(0.0, self.monotonic() - active.last_success_monotonic)
        stale = age >= active.config.stale_after_seconds
        status = {"connected": False, "available": not stale, "stale": stale}
        # Keep the successful snapshot and its observation time intact. Only the
        # connection status is new telemetry; never replay cached measurements.
        children = {name: {**reading, **status} for name, reading in active.last_good.items()}
        for device in active.entry["devices"]:
            device["state"] = children[device["ups_name"]]
            schedule_telemetry_delivery(
                process_state=self.runtime.process_state, telemetry_client=self.telemetry, auth_context=self.runtime.auth,
                config_id=config_id, device_id=device["device_id"], container_id=active.entry.get("container_id"),
                metrics=status, units={}, timestamp=now,
            )
        state = {
            **status, "last_poll_failed_at": now,
            "last_error": error, "reauth_required": error == "authentication", "upses": children,
        }
        self.registry.update_state(config_id, state, device_id=active.entry.get("server_id") or active.entry["device_id"])
        self.poll_status[config_id] = {"connected": False, "stale": stale, "last_failure_at": now, "failure_count": active.failure_count, "last_error": error}

    def _transitions(self, active: ActiveServer, ups_name: str, device_id: str, state: dict[str, Any]) -> None:
        previous = active.baseline.get(ups_name)
        current = {key: bool(state.get(key, False)) for key in ("on_battery", "low_battery")}
        active.baseline[ups_name] = current
        if previous is None:
            return
        for key, value in current.items():
            if previous.get(key) == value:
                continue
            schedule_event_delivery(
                process_state=self.runtime.process_state, event_client=self.event_client, auth_context=self.runtime.auth,
                event_type=EVENTS[(key, value)], device={**active.entry, "device_id": device_id, "parent_device_id": active.entry["server_id"]},
                payload={"ups_name": ups_name, key: value}, source="piphi-network-nut", severity="warning" if value else "info", record_event=self.record_event,
            )

    def _persist(self, config_id: str, active: ActiveServer) -> None:
        data = self.store.load()
        data[config_id] = {
            "container_id": active.entry.get("container_id"),
            "server_id": active.entry["server_id"],
            "last_good": active.last_good,
            "baseline": active.baseline,
        }
        self.store.save(data)
