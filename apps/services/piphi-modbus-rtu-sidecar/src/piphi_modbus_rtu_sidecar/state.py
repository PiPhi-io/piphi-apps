from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from weakref import WeakValueDictionary

from fastapi import HTTPException

from piphi_runtime_kit_python import (
    AutomationRegistry,
    RuntimeConfigSnapshot,
    RuntimeConfigSyncResponse,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
)

from . import retirement
from .contract import CAPABILITIES, COMMANDS
from .schemas import DeviceConfig
from .profile import decode_point, encode_point, point_metadata, profile_hash
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION
from .transport import BoundedQueue, EventBuffer, SerialRTUSession
from .security import safe_error_code, verify_profile_trust

logger = logging.getLogger(__name__)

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
controllers: dict[str, "BusController"] = {}
_candidates: dict[str, "BusController"] = {}
_lifecycle_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
session_factory: Callable[[DeviceConfig], SerialRTUSession] = SerialRTUSession


class _SupersededSnapshot(Exception):
    pass


class SnapshotFence:
    """Serialize snapshots, but let individual lifecycle changes preempt them."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.revision = 0
        self.changing = 0
        self.generation: int | None = None

    @contextmanager
    def change(self) -> Iterator[None]:
        self.changing += 1
        self.revision += 1
        try:
            yield
        finally:
            self.changing -= 1
            self.revision += 1

    def retire(self, key: str) -> None:
        # Close can fail or be cancelled. A retry after the interrupted snapshot
        # exits must not lose that snapshot's (not yet committed) generation.
        generations = (config_sync.get_current_generation(), self.generation)
        retirement.retire(key, max((g for g in generations if g is not None), default=None))


snapshot_fence = SnapshotFence()


async def apply_snapshot(
    snapshot: RuntimeConfigSnapshot, *, revision: int | None = None
) -> RuntimeConfigSyncResponse:
    fence = snapshot_fence
    if revision is None:
        revision = fence.revision

    def check() -> None:
        if fence.changing or revision != fence.revision:
            raise _SupersededSnapshot

    def owned_ids() -> list[str]:
        return [
            key for key, controller in controllers.items()
            if controller.snapshot_scope == snapshot.container_id
        ]

    async def apply_row(config: DeviceConfig) -> None:
        check()
        await _apply_config(config, check, snapshot_scope=snapshot.container_id)
        check()

    async def remove_row(config_id: str) -> bool:
        check()
        removed = await _remove_config(config_id)
        check()
        return removed

    async with fence.lock:
        try:
            check()
            evidence = retirement.SnapshotEvidence.from_snapshot(snapshot)
            current, blocked = evidence.check()
            config_sync.process_state.current_generation = current
            active = owned_ids()
            foreign = set(registry.ids()) - set(active)
            if blocked or any(config.id in foreign for config in snapshot.configs):
                raise _SupersededSnapshot
            fence.generation = snapshot.generation
            result = await config_sync.apply_snapshot(
                snapshot=snapshot,
                active_config_ids=active,
                apply_config=apply_row,
                remove_config=remove_row,
                get_active_config_ids=owned_ids,
            )
            if result.status == "synced":
                try:
                    evidence.commit()
                except Exception:
                    config_sync.process_state.current_generation = current
                    raise
            return result
        except _SupersededSnapshot:
            return config_sync.build_stale_response(
                snapshot=snapshot, active_config_ids=owned_ids()
            )
        finally:
            fence.generation = None


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "host": config.host,
        "alias": config.alias,
        "config": config.model_dump(exclude={"serial_port", "profile_signature"}),
    }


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


async def apply_config(config: DeviceConfig) -> None:
    with snapshot_fence.change():
        await _apply_config(config)


async def _apply_config(
    config: DeviceConfig, check: Callable[[], None] | None = None, *, snapshot_scope: str | None = None
) -> None:
    entry = make_entry(config)
    config_id = str(entry["config_id"])
    verify_profile_trust(
        digest=profile_hash(config),
        declared_digest=config.profile_sha256,
        signature=config.profile_signature,
    )
    configured_port = os.path.abspath(config.serial_port)
    resolved_port = os.path.realpath(config.serial_port)
    production = (
        os.getenv("PIPHI_ENV", "").lower() == "production"
        or os.getenv("ENVIRONMENT", "").lower() == "production"
    )
    if production and not configured_port.startswith("/dev/serial/by-id/"):
        raise ValueError("serial_port_outside_allowed_device_mount")
    for active_id, controller in (*controllers.items(), *_candidates.items()):
        if active_id != config_id and os.path.realpath(controller.config.serial_port) == resolved_port:
            raise ValueError("serial_port_already_configured")
    lock = _lifecycle_locks.setdefault(config_id, asyncio.Lock())
    previous = controllers.get(config_id)
    if lock.locked() or config_id in _candidates or (previous and previous.retiring):
        raise ValueError("serial_bus_busy")
    if previous and previous.snapshot_scope != snapshot_scope:
        raise ValueError("serial_bus_busy")
    if snapshot_scope is None:
        retirement.check_parent(config_id)
    elif previous and previous.port_open and (
        previous.config.model_dump(exclude={"config_id"}) == config.model_dump(exclude={"config_id"})
    ):
        # An exact replay must not probe an already exclusively owned port.
        return
    async with lock:
        candidate = BusController(config=config, entry=entry, session=session_factory(config))
        candidate.snapshot_scope = snapshot_scope
        _candidates[config_id] = candidate
        try:
            opened = await candidate.open()
            if check is not None:
                check()
            candidate.ensure_active()
            if not opened and (previous is not None or production):
                if previous is not None:
                    raise ValueError("serial_reconfiguration_failed_previous_session_preserved")
                raise ValueError("serial_configuration_probe_failed")
            if snapshot_scope is None:
                retirement.check_parent(config_id, claim=True)
            if previous is not None:
                await previous.close()
                if check is not None:
                    try:
                        check()
                    except _SupersededSnapshot:
                        # A concurrent removal of this ID owns its registry
                        # cleanup. Otherwise the old, now closed owner cannot
                        # remain active or block a fresh parent registration.
                        if not candidate.retiring:
                            snapshot_fence.retire(config_id)
                            retirement.release(config_id)
                            del controllers[config_id]
                            registry.remove(config_id)
                        raise
                candidate.ensure_active()
        except BaseException:
            # Keep even an unpublished descriptor reachable if cleanup fails.
            await candidate.close()
            del _candidates[config_id]
            raise
        controllers[config_id] = candidate
        del _candidates[config_id]
    registry.set(config_id, entry)
    registry.update_state(
        config_id,
        candidate.state(),
        device_id=entry["device_id"],
    )
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"host": config.host, "alias": config.alias},
    )


async def _close_owners(config_id: str, *, record_removal: bool = False) -> None:
    # Fence a probe or replacement before waiting for its lifecycle lock.
    # Failed/cancelled closes leave their owners retired and retryable.
    for owners in (controllers, _candidates):
        if controller := owners.get(config_id):
            controller.retire()
    if record_removal:
        # An idempotent parent retry may be the first request after restart.
        # Fence new work before the write, but keep ownership if it fails.
        snapshot_fence.retire(config_id)
    lock = _lifecycle_locks.setdefault(config_id, asyncio.Lock())
    async with lock:
        for owners in (_candidates, controllers):
            if controller := owners.get(config_id):
                await controller.close()
                del owners[config_id]


async def remove_config(config_id: str) -> bool:
    with snapshot_fence.change():
        return await _remove_config(config_id)


async def _remove_config(config_id: str) -> bool:
    await _close_owners(config_id, record_removal=True)
    retirement.release(config_id)
    entry = registry.remove(config_id)
    if entry is None:
        return False
    append_runtime_event(
        "runtime.config.removed",
        entry,
        {"host": entry.get("host"), "alias": entry.get("alias")},
    )
    return True


async def shutdown_controllers() -> None:
    with snapshot_fence.change():
        await _shutdown_controllers()


async def _shutdown_controllers() -> None:
    for config_id in dict.fromkeys((*controllers, *_candidates)):
        try:
            await _close_owners(config_id)
        except Exception as exc:
            logger.error(
                "modbus_serial_close_failed config_id=%s error=%s",
                config_id,
                safe_error_code(exc),
            )


class BusController:
    def __init__(
        self,
        *,
        config: DeviceConfig,
        entry: dict[str, Any],
        session: SerialRTUSession,
    ) -> None:
        self.config = config
        self.entry = entry
        self.session = session
        self.snapshot_scope: str | None = None
        self._operations = BoundedQueue(config.queue_capacity)
        self.retiring = False
        self._closed = False
        self.events = EventBuffer(config.event_capacity)
        self.port_open = False
        self.values: dict[str, dict[str, Any]] = {}
        self.last_error_code: str | None = None
        self.reconnect_count = 0
        self.request_success_count = 0
        self.request_failure_count = 0
        self.timeout_count = 0
        self.crc_error_count = 0
        self.lrc_error_count = 0
        self.transport_error_count = 0
        self.last_poll_duration_ms = 0.0
        self.unit_health: dict[int, dict[str, Any]] = {}
        self._profile_hash = profile_hash(config)

    async def open(self) -> bool:
        if not await self._operations.submit(self._open_port):
            return False
        await self.refresh_all()
        if self.config.registers and not any(
            value.get("quality") == "good" for value in self.values.values()
        ):
            await self._operations.submit(self._close_port)
            return False
        return True

    async def _open_port(self) -> bool:
        self.ensure_active()
        try:
            await self.session.open()
        except (OSError, ValueError) as exc:
            self.last_error_code = safe_error_code(exc)
            self.port_open = False
            return False
        self.ensure_active()
        self.port_open = True
        self.last_error_code = None
        self.events.append("serial.connected", {"profile_hash": self._profile_hash})
        return True

    def ensure_active(self) -> None:
        if self.retiring:
            raise RuntimeError("serial_bus_retiring")

    def retire(self) -> None:
        if self.retiring:
            return
        self.retiring = True
        self._operations.accepting = False
        self.session.queue.accepting = False
        self.port_open = False
        self._publish_state()

    async def close(self) -> None:
        self.retire()
        async with self._operations.exclusive:
            if not self._closed:
                await self._close_port()
                self._closed = True

    async def _close_port(self) -> None:
        try:
            await self.session.close()
        finally:
            self.port_open = False

    async def reconnect(self) -> bool:
        return await self._operations.submit(self._reconnect)

    async def _reconnect(self) -> bool:
        await self._close_port()
        self.ensure_active()
        self.reconnect_count += 1
        reopened = await self._open_port()
        if reopened:
            self.events.append("serial.recovered", {"reconnect_count": self.reconnect_count})
        return reopened

    async def refresh_all(self) -> dict[str, dict[str, Any]]:
        self.ensure_active()
        started_at = time.monotonic()
        for profile in self.config.registers:
            await self.refresh_point(profile.id)
        self.last_poll_duration_ms = round((time.monotonic() - started_at) * 1000, 3)
        return self.values

    async def refresh_point(self, point_id: str) -> dict[str, Any]:
        self.ensure_active()
        started_at = time.monotonic()
        profile = self.point(point_id)
        previous = self.values.get(point_id, {}).get("value")
        health = self.unit_health.setdefault(
            profile.unit_id,
            {
                "unit_id": profile.unit_id,
                "success_count": 0,
                "failure_count": 0,
                "consecutive_error_count": 0,
                "last_success_at": None,
                "last_error_code": None,
            },
        )
        try:
            try:
                words = await self._operations.submit(lambda: self.session.read(profile))
            except (ConnectionError, OSError):
                if not await self.reconnect():
                    raise
                words = await self._operations.submit(lambda: self.session.read(profile))
            self.ensure_active()
            value = decode_point(profile, words)
            timestamp = datetime.now(UTC).isoformat()
            record = {
                "value": value,
                "quality": "good",
                "updated_at": timestamp,
                "error_code": None,
            }
            self.request_success_count += 1
            health.update(
                success_count=int(health["success_count"]) + 1,
                consecutive_error_count=0,
                last_success_at=timestamp,
                last_error_code=None,
            )
            self.last_error_code = None
            if previous != value:
                self.events.append(
                    "point.changed",
                    {"point_id": point_id, "previous": previous, "value": value},
                )
        except (ConnectionError, OSError, TimeoutError, ValueError) as exc:
            self.ensure_active()
            self.last_error_code = safe_error_code(exc)
            self.request_failure_count += 1
            if isinstance(exc, TimeoutError):
                self.timeout_count += 1
            elif self.last_error_code == "invalid_modbus_crc":
                self.crc_error_count += 1
            elif self.last_error_code == "invalid_modbus_lrc":
                self.lrc_error_count += 1
            else:
                self.transport_error_count += 1
            health.update(
                failure_count=int(health["failure_count"]) + 1,
                consecutive_error_count=int(health["consecutive_error_count"]) + 1,
                last_error_code=self.last_error_code,
            )
            record = {
                **self.values.get(point_id, {}),
                "quality": "unavailable",
                "error_code": self.last_error_code,
            }
            self.events.append(
                "point.read_failed",
                {"point_id": point_id, "error_code": self.last_error_code},
            )
        self.values[point_id] = record
        self.last_poll_duration_ms = round((time.monotonic() - started_at) * 1000, 3)
        self._publish_state()
        return record

    async def write_point(self, point_id: str, value: Any) -> dict[str, Any]:
        self.ensure_active()
        if not self.config.writes_enabled:
            raise ValueError("writes_disabled")
        profile = self.point(point_id)
        encoded = encode_point(profile, value)
        try:
            await self._operations.submit(lambda: self.session.write(profile, encoded))
        except (ConnectionError, OSError) as exc:
            await self.reconnect()
            raise ConnectionError("write_outcome_unknown") from exc
        confirmed = await self.refresh_point(point_id)
        if confirmed.get("quality") != "good" or confirmed.get("value") != value:
            raise ValueError("write_readback_mismatch")
        self.events.append("point.write_succeeded", {"point_id": point_id, "value": value})
        return confirmed

    async def write_coils(
        self, point_ids: list[str], values: list[bool]
    ) -> dict[str, Any]:
        self.ensure_active()
        if not self.config.writes_enabled:
            raise ValueError("writes_disabled")
        points = [self.point(point_id) for point_id in point_ids]
        try:
            await self._operations.submit(lambda: self.session.write_coils(points, values))
        except (ConnectionError, OSError) as exc:
            await self.reconnect()
            raise ConnectionError("write_outcome_unknown") from exc
        confirmed = [await self.refresh_point(point_id) for point_id in point_ids]
        confirmed_values = [record.get("value") for record in confirmed]
        if confirmed_values != values or any(
            record.get("quality") != "good" for record in confirmed
        ):
            raise ValueError("write_readback_mismatch")
        self.events.append(
            "coil_group.write_succeeded",
            {"point_ids": point_ids, "values": values},
        )
        return {"point_ids": point_ids, "values": confirmed_values}

    def point(self, point_id: str):
        profile = next((item for item in self.config.registers if item.id == point_id), None)
        if profile is None:
            raise ValueError("unknown_profile_point")
        return profile

    def state(self) -> dict[str, Any]:
        responsive_units = {
            point.unit_id
            for point in self.config.registers
            if self.values.get(point.id, {}).get("quality") == "good"
        }
        return {
            "connected": self.port_open and bool(responsive_units),
            "service_available": not self.retiring,
            "port_open": self.port_open,
            "adapter_identity": hashlib.sha256(
                os.path.basename(self.config.serial_port).encode()
            ).hexdigest()[:16],
            "responsive_unit_ids": sorted(responsive_units),
            "profile_id": self.config.profile_id,
            "profile_version": self.config.profile_version,
            "profile_hash": self._profile_hash,
            "queue_depth": self._operations.pending,
            "queue_capacity": self._operations.capacity,
            "queue_high_water_mark": self._operations.high_water_mark,
            "reconnect_count": self.reconnect_count,
            "request_success_count": self.request_success_count,
            "request_failure_count": self.request_failure_count,
            "timeout_count": self.timeout_count,
            "crc_error_count": self.crc_error_count,
            "lrc_error_count": self.lrc_error_count,
            "transport_error_count": self.transport_error_count,
            "poll_duration_ms": self.last_poll_duration_ms,
            "unit_health": [
                dict(self.unit_health[unit_id]) for unit_id in sorted(self.unit_health)
            ],
            "last_error_code": self.last_error_code,
            "points": self.values,
            "config_id": self.entry["config_id"],
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "schema_version": "piphi.modbus.snapshot.v1",
            **self.state(),
            "points": [
                {**point_metadata(point), **self.values.get(point.id, {"quality": "unknown"})}
                for point in self.config.registers
            ],
            "stream_id": self.events.stream_id,
            "latest_sequence": self.events.read().latest_sequence,
            "dropped_event_count": self.events.dropped,
        }

    def _publish_state(self) -> None:
        if controllers.get(str(self.entry["config_id"])) is not self:
            return
        registry.update_state(
            str(self.entry["config_id"]),
            self.state(),
            device_id=str(self.entry["device_id"]),
        )


def get_controller(config_id: str | None = None) -> BusController:
    if config_id:
        controller = controllers.get(config_id)
    elif len(controllers) == 1:
        controller = next(iter(controllers.values()))
    else:
        controller = None
    if controller is None:
        raise HTTPException(status_code=404, detail="Unknown or ambiguous Modbus configuration")
    if controller.retiring:
        raise HTTPException(status_code=409, detail="Modbus configuration is retiring")
    return controller


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():
        def handler(request, *, _command_name=command_name):
            target = getattr(request, "target", None)
            target = target if isinstance(target, dict) else {}
            device_id = str(request.device_id or target.get("device_id") or "modbus-rtu-service")
            config_id = str(request.config_id or target.get("config_id") or device_id)
            entry = registry.get(config_id) or {
                "device_id": device_id,
                "config_id": config_id,
            }
            event = append_runtime_event(
                "runtime.command.received",
                entry,
                {
                    "command": _command_name,
                    "device_id": device_id,
                    "entity_id": request.entity_id,
                    "args": request.args,
                    "target": target,
                },
            )
            return {
                "event": event,
                "command": _command_name,
                "device_id": device_id,
                "config_id": config_id,
                "target": target,
                "params": request.args,
            }

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


_register_automation_actions()
