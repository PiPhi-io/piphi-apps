from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationRegistry,
    ConfigSyncCoordinator,
    RuntimeConfig,
    RuntimeConfigSnapshot,
    RuntimeConfigSyncResponse,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    resolve_config_id,
    validate_typed_configs,
)

from .contract import CAPABILITIES, COMMANDS
from .parent_contract_v1 import KeyEvent, PropertyQuery, Request
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION
from .transport import (
    AdbCommandTimeoutError,
    AdbIdentityMismatchError,
    AdbOfflineError,
    AdbOutcomeUnknownError,
    AdbSession,
    AdbTransportError,
    AdbUnauthorizedError,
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
automations = AutomationRegistry(
    idempotency_store=SQLiteAutomationIdempotencyStore(
        os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3")
    )
)

capabilities = CAPABILITIES
commands = COMMANDS
controllers: dict[str, AdbController] = {}
_lifecycle_lock = asyncio.Lock()
_removed_generation: int | None = None
# A failed rollback can leave a second endpoint owned by the same config.
_pending_cleanup: dict[str, AdbController] = {}
session_factory: Callable[[DeviceConfig], AdbSession] = AdbSession


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "alias": config.alias,
        "config": config.model_dump(exclude={"host"}),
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
    async with _lifecycle_lock:
        await _apply_config(config)


def _owned_ids() -> list[str]:
    return sorted(controllers.keys() | _pending_cleanup.keys() | set(registry.ids()))


async def runtime_state_payload(
    *, refresh: bool, refresh_request_id: str | None
) -> dict[str, Any]:
    async with _lifecycle_lock:
        payload = await starter.state.response(
            refresh=refresh, refresh_request_id=refresh_request_id
        )
        owners = _owned_ids()
        payload["owned_config_ids"] = owners
        payload["summary"] = {
            "active_config_count": len(owners),
            "recent_event_count": len(registry.recent_events),
        }
        return payload


async def apply_snapshot(
    snapshot: RuntimeConfigSnapshot, coordinator: ConfigSyncCoordinator
) -> RuntimeConfigSyncResponse:
    """Serialize the kit's generation check, reconciliation, commit and response."""
    global _removed_generation
    async with _lifecycle_lock:
        owners = _owned_ids()
        by_id: dict[str, DeviceConfig] = {}
        if snapshot.configs:
            # The kit accepts equal generations. An explicit removal supersedes
            # that generation; a replay must not recreate the removed lease.
            if coordinator.is_stale(snapshot) or (
                _removed_generation is not None
                and (snapshot.generation is None or snapshot.generation <= _removed_generation)
            ):
                return coordinator.build_stale_response(snapshot=snapshot, active_config_ids=owners)
            if len(snapshot.configs) > 1:
                raise ValueError("adb_sidecar_supports_one_target")
            # The coordinator diffs on .id; the registry uses the effective config_id.
            [config] = validate_typed_configs(snapshot.configs, DeviceConfig)
            config_id = resolve_config_id(config)
            by_id[config_id] = config
            snapshot = snapshot.model_copy(
                update={"configs": [config.model_copy(update={"id": config_id})]}
            )

        async def apply_original(item: RuntimeConfig) -> None:
            await _apply_config(by_id[item.id])

        response = await coordinator.apply_snapshot(
            snapshot=snapshot,
            active_config_ids=owners,
            apply_config=apply_original,
            remove_config=_remove_config,
            get_active_config_ids=_owned_ids,
        )
        if response.status == "synced":
            _removed_generation = None if snapshot.configs else response.generation
        return response


async def _apply_config(config: DeviceConfig) -> None:
    entry = make_entry(config)
    config_id = str(entry["config_id"])
    if set(_owned_ids()) - {config_id}:
        raise ValueError("adb_sidecar_supports_one_target")
    previous = controllers.get(config_id)
    if config_id in _pending_cleanup or (previous and previous._closed):
        raise ValueError("adb_cleanup_pending")
    candidate = AdbController(
        config=config,
        entry=entry,
        session=session_factory(config),
    )
    shared = previous is not None and (
        previous.config.host, previous.config.port
    ) == (config.host, config.port)
    try:
        if previous is not None:
            await previous.pause()
        if not shared:
            _pending_cleanup[config_id] = candidate
        if not await candidate.open():
            if previous is not None:
                raise ValueError("adb_reconfiguration_failed_previous_session_preserved")
            raise ValueError("adb_target_not_ready")
        if previous is not None:
            await previous.close(disconnect=not shared)
    except BaseException as error:
        if previous is not None:
            previous._paused = False
        try:
            await _cleanup_candidate(config_id)
        except Exception:
            # Preserve caller cancellation; the candidate remains owned for retry.
            if not isinstance(error, asyncio.CancelledError):
                raise
        raise
    _pending_cleanup.pop(config_id, None)
    controllers[config_id] = candidate
    registry.set(config_id, entry)
    registry.update_state(
        config_id,
        candidate.state(),
        device_id=entry["device_id"],
    )
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"alias": config.alias},
    )


async def _cleanup_candidate(config_id: str) -> bool:
    candidate = _pending_cleanup.get(config_id)
    if candidate is None:
        return False
    await candidate.close()
    del _pending_cleanup[config_id]
    return True


async def _close_owned(config_id: str) -> bool:
    controller = controllers.get(config_id)
    if controller is not None:
        await controller.close()
        del controllers[config_id]
    cleaned = await _cleanup_candidate(config_id)
    return cleaned or controller is not None


async def remove_config(config_id: str) -> bool:
    global _removed_generation
    async with _lifecycle_lock:
        # A scoped ID cannot prove ownership of a legacy raw ID or a sibling.
        if set(_owned_ids()) - {config_id}:
            raise HTTPException(status_code=409, detail="adb_config_ownership_conflict")
        removed = await _remove_config(config_id)
        _removed_generation = config_sync.get_current_generation()
        return removed


async def _remove_config(config_id: str) -> bool:
    closed = await _close_owned(config_id)
    entry = registry.remove(config_id)
    if entry is None:
        return closed
    append_runtime_event(
        "runtime.config.removed",
        entry,
        {"alias": entry.get("alias")},
    )
    return True


async def shutdown_controllers() -> None:
    async with _lifecycle_lock:
        for config_id in controllers.keys() | _pending_cleanup.keys():
            await _close_owned(config_id)


class AdbController:
    def __init__(
        self,
        *,
        config: DeviceConfig,
        entry: dict[str, Any],
        session: AdbSession,
    ) -> None:
        self.config = config
        self.entry = entry
        self.session = session
        self.lifecycle = "starting"
        self.last_error_code: str | None = None
        self.reconnect_count = 0
        self.request_success_count = 0
        self.request_failure_count = 0
        self.timeout_count = 0
        self.transport_error_count = 0
        self.last_operation_duration_ms = 0.0
        self._closed = False
        self._paused = False
        self._executing = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._recovery_task: asyncio.Task[None] | None = None

    async def open(self) -> bool:
        self._require_active()
        self.lifecycle = "connecting"
        try:
            await self.session.open()
        except AdbUnauthorizedError:
            self.lifecycle = "unauthorized"
            self.last_error_code = "unauthorized"
            self._publish_state()
            return False
        except AdbIdentityMismatchError:
            self.lifecycle = "degraded"
            self.last_error_code = "identity_mismatch"
            self._publish_state()
            return False
        except (AdbTransportError, OSError):
            self.lifecycle = "offline"
            self.last_error_code = "offline"
            self._publish_state()
            return False
        self.lifecycle = "ready"
        self.last_error_code = None
        self._publish_state()
        return True

    @property
    def active(self) -> bool:
        return not self._closed and not self._paused

    def _require_active(self) -> None:
        if not self.active:
            raise AdbOfflineError("adb_controller_inactive")

    async def pause(self) -> None:
        self._paused = True
        task = self._recovery_task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self._recovery_task = None
        await self._idle.wait()
        await self.session.queue.drain()

    async def close(self, *, disconnect: bool = True) -> None:
        self._closed = True
        self.lifecycle = "stopping"
        await self.pause()
        if disconnect:
            await self.session.queue.run_exclusive(self.session.close)
        else:
            self.session.connected = False
            self.session.authorized = False
        self.lifecycle = "stopped"

    async def reconnect(self) -> bool:
        self._require_active()

        async def operation() -> bool:
            self._require_active()
            self.reconnect_count += 1
            self.lifecycle = "connecting"
            await self.session.close()
            return await self.open()

        return await self.session.queue.submit(operation)

    async def execute(self, request: Request) -> dict[str, Any]:
        self._require_active()
        self._executing += 1
        self._idle.clear()
        try:
            return await self._execute(request)
        finally:
            self._executing -= 1
            if not self._executing:
                self._idle.set()

    async def _execute(self, request: Request) -> dict[str, Any]:
        if not self.session.target_id or request.target.target_id != self.session.target_id:
            raise ValueError("unknown_target_lease")
        started_at = time.monotonic()
        try:
            if self.lifecycle != "ready" and not await self.reconnect():
                if self.lifecycle == "unauthorized":
                    raise AdbUnauthorizedError("adb_target_unauthorized")
                raise AdbOfflineError("adb_target_offline")
            if isinstance(request.command, PropertyQuery):
                try:
                    values = await self.session.query_properties(
                        request.command.properties,
                        timeout_ms=request.timeout_ms,
                    )
                except AdbOfflineError:
                    if not await self.reconnect():
                        raise
                    values = await self.session.query_properties(
                        request.command.properties,
                        timeout_ms=request.timeout_ms,
                    )
                result: dict[str, Any] = {
                    "operation": "property_query",
                    "properties": values,
                }
            elif isinstance(request.command, KeyEvent):
                try:
                    completed = await self.session.send_key(
                        request.command.key,
                        request.command.repeat,
                        timeout_ms=request.timeout_ms,
                    )
                except AdbOutcomeUnknownError:
                    self._schedule_recovery()
                    raise
                result = {
                    "operation": "key_event",
                    "repeats_completed": completed,
                }
            else:  # pragma: no cover - discriminated contract is closed
                raise TypeError("unsupported_operation")
            self.request_success_count += 1
            self.last_error_code = None
            return result
        except AdbCommandTimeoutError:
            self.timeout_count += 1
            self.request_failure_count += 1
            self.last_error_code = "timeout"
            raise
        except (AdbTransportError, OSError):
            self.transport_error_count += 1
            self.request_failure_count += 1
            if self.last_error_code is None:
                self.last_error_code = "transport_error"
            raise
        finally:
            self.last_operation_duration_ms = round(
                (time.monotonic() - started_at) * 1000,
                3,
            )
            self._publish_state()

    def state(self) -> dict[str, Any]:
        metadata = self.session.metadata
        return {
            "connected": bool(self.session.connected and self.lifecycle == "ready"),
            "authorized": bool(self.session.authorized),
            "lifecycle": self.lifecycle,
            "service_available": True,
            "target_id": self.session.target_id,
            "device_manufacturer": metadata.get("ro.product.manufacturer"),
            "device_model": metadata.get("ro.product.model"),
            "android_release": metadata.get("ro.build.version.release"),
            "android_sdk": metadata.get("ro.build.version.sdk"),
            "queue_depth": self.session.queue.pending,
            "queue_capacity": self.session.queue.capacity,
            "queue_high_water_mark": self.session.queue.high_water_mark,
            "reconnect_count": self.reconnect_count,
            "request_success_count": self.request_success_count,
            "request_failure_count": self.request_failure_count,
            "timeout_count": self.timeout_count,
            "transport_error_count": self.transport_error_count,
            "operation_duration_ms": self.last_operation_duration_ms,
            "last_error_code": self.last_error_code,
            "config_id": self.entry["config_id"],
        }

    def snapshot(self) -> dict[str, Any]:
        return {
            "schema_version": "piphi.adb.snapshot.v1",
            **self.state(),
        }

    def record_request_timeout(self) -> None:
        self.timeout_count += 1
        self.request_failure_count += 1
        self.last_error_code = "timeout"
        self._publish_state()

    def _schedule_recovery(self) -> None:
        if not self.active or (
            self._recovery_task is not None and not self._recovery_task.done()
        ):
            return
        self._recovery_task = asyncio.create_task(self._recover_bounded())

    async def _recover_bounded(self) -> None:
        for delay in (0.25, 0.5, 1.0):
            if self._closed:
                return
            await asyncio.sleep(delay)
            if await self.reconnect():
                return

    def _publish_state(self) -> None:
        config_id = str(self.entry["config_id"])
        if self.active and controllers.get(config_id) is self and registry.get(config_id) is not None:
            registry.update_state(
                str(self.entry["config_id"]),
                self.state(),
                device_id=str(self.entry["device_id"]),
            )


def get_controller(config_id: str | None = None) -> AdbController:
    if config_id:
        controller = controllers.get(config_id)
    elif len(controllers) == 1:
        controller = next(iter(controllers.values()))
    else:
        controller = None
    if (controller is not None and not controller.active) or (
        controller is None and _pending_cleanup and (not config_id or config_id in _pending_cleanup)
    ):
        raise HTTPException(status_code=503, detail="adb_controller_inactive")
    if controller is None:
        raise HTTPException(
            status_code=404,
            detail="Unknown or ambiguous Android ADB configuration",
        )
    return controller


def get_controller_by_target(target_id: str) -> AdbController | None:
    return next(
        (
            controller
            for controller in controllers.values()
            if controller.active and controller.session.target_id == target_id
        ),
        None,
    )


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():
        def handler(request, *, _command_name=command_name):
            target = getattr(request, "target", None)
            target = target if isinstance(target, dict) else {}
            device_id = str(request.device_id or target.get("device_id") or "android-adb-service")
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
