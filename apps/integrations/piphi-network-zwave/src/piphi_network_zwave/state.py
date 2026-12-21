from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    schedule_event_delivery,
)

from .contract import CAPABILITIES, COMMANDS
from .runtime_auth import managed_credentials, scoped_json
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION
from .sidecar_client import SidecarError, ZWaveSidecarClient
from .redaction import redact
from . import write_fence
from .write_receipt import binding, contiguous_replay, fresh_node_report, matches_submission, uncertain
from .zwave_model import CAPABILITY_COMMANDS, entity_response, is_identity, normalize_snapshot, resolve_command_value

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
node_models: dict[str, list[dict[str, Any]]] = {}
supervisors: dict[str, "SidecarSupervisor"] = {}
client_factory: Callable[[], ZWaveSidecarClient] = ZWaveSidecarClient
CONFIG_STORE_PATH = Path(os.getenv("PIPHI_ZWAVE_CONFIG_STORE_PATH", "./data/controller-configs.json"))

# Every config addresses the same managed radio, including replacement supervisors.
_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def controller_lock() -> asyncio.Lock:
    return _locks.setdefault("managed", asyncio.Lock())


def check_controller(snapshot: dict, expected: str | None = None) -> str:
    controller = snapshot.get("controller")
    identity = controller.get("controllerIdentityHash") if isinstance(controller, dict) else None
    network = controller.get("networkIdentityHash") if isinstance(controller, dict) else None
    if (not is_identity(identity) or (expected and expected != identity)
            or not is_identity(network) or network == identity
            or any(active.identity != identity or active.network != network for active in supervisors.values())):
        raise SidecarError("controller_identity_mismatch")
    return identity


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "alias": config.alias,
        "config": config.model_dump(),
    }


def append_runtime_event(
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
    *,
    severity: str = "info",
    deliver: bool = False,
) -> dict[str, Any]:
    event = build_local_event_record(
        event_type=event_type,
        device=device,
        payload=redact(payload or {}),
        source=INTEGRATION_ID,
        severity=severity,
    )
    registry.append_event(event)
    if deliver and runtime.auth.container_id and runtime.auth.internal_token:
        schedule_event_delivery(
            process_state=runtime.process_state,
            event_client=starter.event_client,
            auth_context=runtime.auth,
            event_type=event_type,
            device=device,
            payload=redact(payload or {}),
            source=INTEGRATION_ID,
            severity=severity,
            on_error=_log_delivery_error,
        )
    return event


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    return entry


def entities_for_config(config_id: str) -> list[dict[str, Any]]:
    return [entity_response(model) for model in node_models.get(config_id, [])]


def all_entities() -> list[dict[str, Any]]:
    return [
        entity_response(model)
        for config_id in sorted(node_models)
        for model in node_models[config_id]
    ]


def find_node_model(config_id: str, device_id: str) -> dict[str, Any]:
    model = next(
        (
            item
            for item in node_models.get(config_id, [])
            if str(item.get("device_id")) == device_id
        ),
        None,
    )
    if model is None:
        raise ValueError("unknown_zwave_entity")
    return model


async def apply_config(config: DeviceConfig, *, persist: bool = True) -> None:
    async with controller_lock():
        await _apply_config_locked(config, persist=persist)


async def _apply_config_locked(config: DeviceConfig, *, persist: bool) -> None:
    entry = make_entry(config)
    config_id = str(entry["config_id"])
    previous = supervisors.get(config_id)
    previous_models = list(node_models.get(config_id, []))
    previous_state = copy.deepcopy(registry.state_snapshots.get(config_id))
    supervisor = SidecarSupervisor(entry=entry, config=config, client=client_factory())
    if previous:
        supervisor.stream_id = previous.stream_id
        supervisor.cursor = previous.cursor
        supervisor.high_water = previous.high_water
    try:
        await supervisor._sync_snapshot_locked(reason="config_applied", advance_cursor=not previous)
        if not supervisor.connected:
            raise ValueError("controller_dependency_not_ready")
        entry["config"]["expected_controller_identity_hash"] = supervisor.identity
        entry["config"]["expected_network_identity_hash"] = supervisor.network
        if persist:
            await _persist_config_replacement(config_id, entry["config"])
    except (SidecarError, TypeError, ValueError, OSError) as exc:
        node_models[config_id] = previous_models
        _restore_registry_state(config_id, previous_state)
        await supervisor.stop()
        raise ValueError("controller_configuration_unavailable") from exc
    if previous:
        await previous.stop()
    registry.set(config_id, entry)
    supervisors[config_id] = supervisor
    supervisor.start()
    append_runtime_event(
        "zwave.config.applied",
        entry,
        {"alias": config.alias, "sidecar_connected": supervisor.connected},
    )


async def remove_config(config_id: str) -> bool:
    async with controller_lock():
        return await _remove_config_locked(config_id)


async def _remove_config_locked(config_id: str) -> bool:
    if registry.get(config_id) is None:
        return False
    await _persist_config_removal(config_id)
    supervisor = supervisors.pop(config_id, None)
    if supervisor:
        await supervisor.stop()
    node_models.pop(config_id, None)
    entry = registry.remove(config_id)
    assert entry is not None
    append_runtime_event("zwave.config.removed", entry, {"alias": entry.get("alias")})
    return True


async def restore_persisted_configs() -> None:
    container, token = managed_credentials()
    if not container or not token:
        return
    try:
        raw = scoped_json(CONFIG_STORE_PATH.read_bytes(), container)
        if not isinstance(raw, list):
            raise ValueError("expected controller list")
        # Validate the entire file before the first sidecar call.
        configs = [DeviceConfig.model_validate(item) for item in raw]
        if any(config.container_id != container for config in configs):
            raise ValueError("unbound controller")
        # All aliases address one managed radio. Only explicit configuration
        # may learn its identities; startup must already know both.
        pins = set()
        for config in configs:
            controller = config.expected_controller_identity_hash
            network = config.expected_network_identity_hash
            if not is_identity(controller) or not is_identity(network) or controller == network:
                raise ValueError("missing or invalid controller pins")
            pins.add((controller, network))
        if len(pins) > 1:
            raise ValueError("conflicting controller pins")
        ids = [str(make_entry(config)["config_id"]) for config in configs]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate controller")
    except FileNotFoundError:
        return
    except (ValueError, HTTPException, RecursionError):
        logger.warning("zwave_startup_invalid_controller_store explicit_reconfiguration_required")
        return
    # Startup is read-only. A partial registry must never replace the source file.
    initial = set(registry.ids())
    try:
        for config_id, config in zip(ids, configs, strict=True):
            if config_id not in initial:
                await apply_config(config, persist=False)
    except BaseException:
        # Lifespan teardown won't run if startup fails or is cancelled.
        for config_id in set(ids) - initial:
            supervisor = supervisors.pop(config_id, None)
            if supervisor:
                await supervisor.stop()
            node_models.pop(config_id, None)
            registry.remove(config_id)
        raise


async def _persist_config_replacement(config_id: str, config: dict[str, Any]) -> None:
    configs = {
        key: entry["config"]
        for key, entry in registry.entries.items()
        if isinstance(entry.get("config"), dict)
    }
    configs[config_id] = config
    _write_config_store([configs[key] for key in sorted(configs)])


async def _persist_config_removal(config_id: str) -> None:
    configs = [
        entry["config"]
        for key, entry in sorted(registry.entries.items())
        if key != config_id and isinstance(entry.get("config"), dict)
    ]
    _write_config_store(configs)


def _write_config_store(configs: list[dict[str, Any]]) -> None:
    CONFIG_STORE_PATH.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # mkstemp opens exclusively with mode 0600 on POSIX, before any data is written.
    fd, name = tempfile.mkstemp(dir=CONFIG_STORE_PATH.parent, suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(configs, stream, separators=(",", ":"))
            stream.write("\n")
        temporary.replace(CONFIG_STORE_PATH)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _restore_registry_state(config_id: str, previous_state: dict[str, Any] | None) -> None:
    if previous_state is None:
        registry.state_snapshots.pop(config_id, None)
    else:
        registry.state_snapshots[config_id] = previous_state


async def shutdown_supervisors() -> None:
    active = list(supervisors.values())
    supervisors.clear()
    await asyncio.gather(*(supervisor.stop() for supervisor in active), return_exceptions=True)


class SidecarSupervisor:
    def __init__(
        self,
        *,
        entry: dict[str, Any],
        config: DeviceConfig,
        client: ZWaveSidecarClient,
    ) -> None:
        self.entry = entry
        self.config = config
        self.client = client
        self.config_id = str(entry["config_id"])
        self.sidecar_config_id = ""
        self.cursor = 0
        self.stream_id = ""
        self.dropped = 0
        self.connected = False
        self.identity = config.expected_controller_identity_hash
        self.network = config.expected_network_identity_hash
        self.high_water = 0
        self.last_error: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop.clear()
            self._task = asyncio.create_task(
                self._run(), name=f"zwave-sidecar-{self.config_id}"
            )

    async def stop(self) -> None:
        self._stop.set()
        task = self._task
        self._task = None
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def sync_snapshot(
        self, *, reason: str, advance_cursor: bool = True
    ) -> dict[str, Any]:
        async with controller_lock():
            if supervisors.get(self.config_id) is not self:
                raise SidecarError("inactive supervisor")
            return await self._sync_snapshot_locked(reason=reason, advance_cursor=advance_cursor)

    async def _sync_snapshot_locked(
        self, *, reason: str, advance_cursor: bool = True
    ) -> dict[str, Any]:
        snapshot = await self.client.snapshot()
        identity = check_controller(snapshot, self.identity)
        network = snapshot["controller"]["networkIdentityHash"]
        if self.network and network != self.network:
            raise SidecarError("network_identity_mismatch")
        sidecar_config_id = snapshot.get("config_id")
        if not isinstance(sidecar_config_id, str) or not sidecar_config_id.strip():
            raise SidecarError("sidecar snapshot omitted config_id")
        snapshot_cursor = snapshot.get("latest_sequence")
        snapshot_stream_id = snapshot.get("stream_id")
        if (not isinstance(snapshot_stream_id, str) or not snapshot_stream_id.strip()
                or type(snapshot_cursor) is not int or snapshot_cursor < 0
                or (self.stream_id == snapshot_stream_id and snapshot_cursor < max(self.cursor, self.high_water))):
            raise SidecarError("invalid snapshot cursor")
        controller = snapshot.get("controller")
        if not isinstance(controller, dict):
            raise SidecarError("sidecar snapshot omitted controller metadata")
        models = normalize_snapshot(
            snapshot,
            config_id=self.config_id,
            controller_alias=self.config.alias,
        )
        dropped = int(snapshot.get("dropped_event_count") or 0)

        self.identity = identity
        self.network = network
        self.sidecar_config_id = sidecar_config_id
        if advance_cursor or snapshot_stream_id != self.stream_id:
            self.cursor = snapshot_cursor
        self.stream_id = snapshot_stream_id
        self.high_water = snapshot_cursor
        self.dropped = dropped
        node_models[self.config_id] = models
        self.connected = bool(controller.get("lifecycle") == "ready")
        self.last_error = None
        _update_registry_from_snapshot(self, snapshot)
        if reason not in {"config_applied", "poll"}:
            append_runtime_event(
                "zwave.events.resynchronized",
                self.entry,
                {
                    "reason": reason,
                    "stream_id": self.stream_id,
                    "cursor": self.cursor,
                    "node_count": len(node_models[self.config_id]),
                },
                deliver=True,
            )
        return snapshot

    def record_failure(self, exc: Exception) -> None:
        was_connected = self.connected
        self.connected = False
        self.last_error = type(exc).__name__
        registry.update_state(
            self.config_id,
            {
                "connected": False,
                "sidecar_status": "unavailable",
                "last_error_code": self.last_error,
                "event_cursor": self.cursor,
            },
            device_id=self.entry["device_id"],
        )
        if was_connected:
            append_runtime_event(
                "zwave.sidecar.disconnected",
                self.entry,
                {"error_code": self.last_error},
                severity="warning",
                deliver=True,
            )

    async def _poll_locked(self) -> None:
        replay = await self.client.events(after=self.cursor)
        stream = replay.get("stream_id")
        dropped = int(replay.get("dropped") or 0)
        if (stream != self.stream_id or dropped < self.dropped
                or not contiguous_replay(replay, self.cursor)):
            await self._sync_snapshot_locked(reason="replay_gap_or_restart")
        elif replay["events"]:
            snapshot = await self._sync_snapshot_locked(reason="poll", advance_cursor=False)
            if stream != self.stream_id:
                return
            if replay["next_cursor"] > self.high_water:
                raise SidecarError("replay exceeds snapshot")
            for event in replay["events"]:
                self._publish_event(event)
                self.cursor = event["sequence"]
            _update_registry_from_snapshot(self, snapshot)
        elif not self.connected:
            await self._sync_snapshot_locked(reason="sidecar_recovered")

    async def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                async with controller_lock():
                    if supervisors.get(self.config_id) is not self:
                        return
                    await self._poll_locked()
                backoff = 1.0
                await asyncio.wait_for(
                    self._stop.wait(), timeout=self.config.event_poll_interval_seconds
                )
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except (SidecarError, TypeError, ValueError) as exc:
                self.record_failure(exc)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=backoff)
                except TimeoutError:
                    pass
                backoff = min(backoff * 2.0, 30.0)

    def _publish_event(self, event: dict[str, Any]) -> None:
        event_type = str(event.get("event_type") or "zwave.event")
        node_id = event.get("node_id")
        endpoint = event.get("endpoint", 0)
        model = next(
            (
                item
                for item in node_models.get(self.config_id, [])
                if item.get("node_id") == node_id and item.get("endpoint") == endpoint
            ),
            self.entry,
        )
        append_runtime_event(
            event_type,
            model,
            {
                "sequence": event.get("sequence"),
                "node_id": node_id,
                "endpoint": endpoint,
                "command_class": event.get("command_class"),
                "value_id": event.get("value_id"),
                "payload": event.get("payload") if isinstance(event.get("payload"), dict) else {},
            },
            deliver=True,
        )


def _update_registry_from_snapshot(
    supervisor: SidecarSupervisor, snapshot: dict[str, Any]
) -> None:
    models = node_models.get(supervisor.config_id, [])
    controller = snapshot.get("controller") if isinstance(snapshot.get("controller"), dict) else {}
    registry.update_state(
        supervisor.config_id,
        {
            "connected": supervisor.connected,
            "sidecar_status": "connected",
            "alias": supervisor.config.alias,
            "config_id": supervisor.config_id,
            "event_cursor": supervisor.cursor,
            "event_stream_id": supervisor.stream_id,
            "dropped_event_count": supervisor.dropped,
            "controller": controller,
            "nodes": {model["device_id"]: model["state"] for model in models},
            "node_count": len({model["node_id"] for model in models}),
            "entity_count": len(models),
            "last_error_code": None,
        },
        device_id=supervisor.entry["device_id"],
    )


async def _write_value(supervisor, model, command, value, key) -> AutomationActionResult:
    if not key:
        return AutomationActionResult.failure("idempotency_key_required")
    config_id = supervisor.config_id
    device_id = model["device_id"]
    value_id, expected = resolve_command_value(model, command=command, value=value)
    capability = next(name for name, action in CAPABILITY_COMMANDS.items() if action == command)
    path = automations.idempotency_store.path
    submitted = None
    try:
        # Keep the entire evidence check inside Core's 30s write budget.
        async with asyncio.timeout(24):
            sidecar_id = supervisor.sidecar_config_id
            before = await supervisor._sync_snapshot_locked(reason="poll", advance_cursor=False)
            current = find_node_model(config_id, device_id)
            if (
                supervisors.get(config_id) is not supervisor or not supervisor.connected
                or supervisor.sidecar_config_id != sidecar_id
                or not current["state"]["connected"]
                or binding(current, capability) != binding(model, capability)
                or resolve_command_value(current, command=command, value=value) != (value_id, expected)
            ):
                return AutomationActionResult.failure("write_target_changed")
            params = {"node_id": model["node_id"], "value_id": value_id, "value": expected}
            attempt = await asyncio.to_thread(write_fence.reserve, path, current, capability, expected)
            if not attempt:
                return AutomationActionResult.failure("write_reconciliation_required", retryable=False)
            submitted = datetime.now(UTC)
            try:
                ack = await supervisor.client.command(
                    config_id=sidecar_id, command="set_value", params=params, idempotency_key=key,
                )
            except Exception:
                await asyncio.to_thread(write_fence.mark_returned, path, attempt)
                return uncertain()
            await asyncio.to_thread(write_fence.mark_returned, path, attempt)
            if not matches_submission(ack, params):
                return uncertain()
            after = await supervisor._sync_snapshot_locked(reason="poll", advance_cursor=False)
            observed = find_node_model(config_id, device_id)
            if resolve_command_value(observed, command=command, value=value) != (value_id, expected):
                return uncertain()
            if after.get("latest_sequence") == before.get("latest_sequence"):
                return uncertain("pending")
            replay = await supervisor.client.events(after=before["latest_sequence"])
            if (
                supervisors.get(config_id) is not supervisor
                or not fresh_node_report(before, after, replay, model, params, submitted)
            ):
                return uncertain("pending")
            # Node updates have no command correlation. Even a perfect match
            # could have been caused by an older command or a physical switch.
            return uncertain("pending", observed=True)
    except Exception:
        # Neither transport errors nor post-write observation failures prove
        # non-delivery. Persist a terminal receipt without sidecar details.
        return uncertain() if submitted else AutomationActionResult.failure("write_preflight_failed")


async def execute_command(
    *,
    config_id: str,
    device_id: str,
    command: str,
    args: dict[str, Any],
    idempotency_key: str | None = None,
) -> dict[str, Any] | AutomationActionResult:
    supervisor = supervisors.get(config_id)
    if supervisor is None or not supervisor.sidecar_config_id:
        raise ValueError("sidecar_not_configured")
    lock = controller_lock()
    try:
        # Leave room for the 24s evidence window inside Core's write timeout.
        async with asyncio.timeout(3):
            await lock.acquire()
    except TimeoutError:
        raise ValueError("controller_busy") from None
    try:
        if supervisors.get(config_id) is not supervisor:
            raise ValueError("controller_replaced")
        return await _execute_locked(supervisor, device_id, command, args, idempotency_key)
    finally:
        lock.release()


async def _execute_locked(supervisor, device_id, command, args, idempotency_key):
    config_id = supervisor.config_id
    if command == "reconnect_driver":
        result = await supervisor.client.command(
            config_id=supervisor.sidecar_config_id, command=command, idempotency_key=idempotency_key
        )
        await supervisor._sync_snapshot_locked(reason="command_reconnect", advance_cursor=False)
        return result

    model = find_node_model(config_id, device_id)
    if command in CAPABILITY_COMMANDS.values():
        return await _write_value(supervisor, model, command, args.get("value"), idempotency_key)
    before = await supervisor._sync_snapshot_locked(reason="poll", advance_cursor=False)
    model = find_node_model(config_id, device_id)
    node_id = int(model["node_id"])
    if command == "refresh":
        sidecar_command = "refresh_node_values"
        params = {"node_id": node_id}
        path = automations.idempotency_store.path
        pending = await asyncio.to_thread(write_fence.outstanding, path, model)
        started = datetime.now(UTC)
    elif command in {"ping_node", "request_node_interview"}:
        sidecar_command = command
        params = {"node_id": node_id}
    else:
        raise ValueError("unsupported_command")
    result = await supervisor.client.command(
        config_id=supervisor.sidecar_config_id,
        command=sidecar_command,
        params=params,
        idempotency_key=idempotency_key,
    )
    after = await supervisor._sync_snapshot_locked(reason=f"command_{command}", advance_cursor=False)
    # Refresh uses the automation result envelope, unlike internal set_value.
    if (command == "refresh" and pending and result.get("status") == "success"
            and not result.get("error") and result.get("config_id") == before["config_id"]
            and result.get("values_refreshed") is True and result.get("replayed") is False
            and result.get("node_id") == node_id and result.get("command") == sidecar_command
            and after["latest_sequence"] > before["latest_sequence"]):
        observed = find_node_model(config_id, device_id)
        replay = await supervisor.client.events(after=before["latest_sequence"])
        for capability, attempts in pending.items():
            if capability not in observed["writable_values"] or binding(model, capability) != binding(observed, capability):
                continue
            actual = observed["state"].get(capability)
            if type(actual) not in (bool, int, float, str):
                continue
            readback = {"node_id": node_id, "value_id": model["writable_values"][capability]["id"],
                        "value": actual}
            if fresh_node_report(before, after, replay, model, readback, started):
                await asyncio.to_thread(write_fence.reconcile, path, attempts)
    append_runtime_event(
        "zwave.command.completed",
        model,
        {"command": command, "node_id": node_id},
        deliver=True,
    )
    return result


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():
        async def handler(request, *, _command_name=command_name):
            raw_target = getattr(request, "target", None)
            target = raw_target if isinstance(raw_target, dict) else {}
            device_id = str(getattr(request, "device_id", None) or target.get("device_id") or "")
            config_id = str(getattr(request, "config_id", None) or target.get("config_id") or "")
            if not config_id or not device_id:
                raise ValueError("config_id_and_device_id_are_required")
            try:
                result = await execute_command(
                    config_id=config_id,
                    device_id=device_id,
                    command=_command_name,
                    args=getattr(request, "args", None) or {},
                    idempotency_key=request.idempotency_key,
                )
            except ValueError as exc:
                if _command_name not in CAPABILITY_COMMANDS.values():
                    raise
                result = AutomationActionResult.failure(str(exc))
            if isinstance(result, AutomationActionResult):
                result.metadata["write_intent"] = getattr(request, "write_intent", None)
                return result
            return {
                "command": _command_name,
                "device_id": device_id,
                "config_id": config_id,
                "result": result,
            }

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


def _log_delivery_error(exc: Exception, context: dict[str, Any]) -> None:
    logger.warning("zwave_event_delivery_failed error=%s context=%s", exc, context)


_register_automation_actions()
