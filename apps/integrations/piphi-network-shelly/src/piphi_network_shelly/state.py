from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import os
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationActionRequest,
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    schedule_event_delivery,
    schedule_telemetry_delivery,
)

from .contract import CAPABILITIES, COMMANDS
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION
from .shelly_client import (
    AioShellyClient,
    ShellyClientError,
    ShellyClientProtocol,
    ShellyIdentityError,
    ShellySnapshot,
    component_type,
    device_mac,
    is_ws_closed,
    merge_status,
)

LOGGER = logging.getLogger(__name__)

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

ClientFactory = Callable[[DeviceConfig], ShellyClientProtocol]
client_factory: ClientFactory = AioShellyClient
runtime_configs: dict[str, DeviceConfig] = {}
sessions: dict[str, DeviceSession] = {}
config_locks: dict[str, asyncio.Lock] = {}
MAX_NOTIFICATION_QUEUE = 128
MAX_EVENT_DEDUP = 256


def utc_now() -> str:
    return datetime.now(tz=UTC).isoformat()


def opaque_host(host: str) -> str:
    return hashlib.sha256(host.encode()).hexdigest()[:12]


def config_lock(config_id: str) -> asyncio.Lock:
    """Serialize lifecycle and commands for one stable Core configuration."""
    return config_locks.setdefault(config_id, asyncio.Lock())


def make_entry(config: DeviceConfig, snapshot: ShellySnapshot) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    info = snapshot.device_info
    mac = device_mac(info)
    device_id = f"shelly-{mac.lower()}"
    return {
        **identity,
        "device_id": device_id,
        "alias": config.alias,
        "host_fingerprint": opaque_host(config.host),
        "mac": mac,
        "model": str(info.get("model") or info.get("app") or "unknown"),
        "generation": int(info.get("gen", 0)),
        "firmware": str(info.get("ver") or "unknown"),
        "auth_enabled": bool(info.get("auth_en")),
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
        payload=payload or {},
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
            payload=payload or {},
            source=INTEGRATION_ID,
            severity=severity,
        )
    return event


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="unknown Shelly configuration")
    return entry


def _number(value: Any) -> float | None:
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def normalize_component(key: str, status: dict[str, Any]) -> dict[str, Any] | None:
    kind = component_type(key)
    if kind is None:
        return None
    channel = int(key.split(":", 1)[1])
    data: dict[str, Any] = {"key": key, "type": kind, "channel": channel}
    if kind == "switch":
        if isinstance(status.get("output"), bool):
            data["on"] = status["output"]
    elif kind == "input" and isinstance(status.get("state"), bool | None):
        data["input_state"] = status.get("state")

    mappings = {
        "apower": "power_w",
        "act_power": "power_w",
        "voltage": "voltage_v",
        "current": "current_a",
    }
    for source, target in mappings.items():
        if (value := _number(status.get(source))) is not None:
            data[target] = value
    energy = status.get("aenergy")
    if isinstance(energy, dict) and (total := _number(energy.get("total"))) is not None:
        data["energy_wh"] = total
    temperature = status.get("temperature")
    if isinstance(temperature, dict) and (celsius := _number(temperature.get("tC"))) is not None:
        data["temperature_c"] = celsius

    # Three-phase EM values remain phase-qualified and never collapse into a fake total.
    if kind == "em":
        for phase in ("a", "b", "c"):
            for suffix, target in (
                ("current", "current_a"),
                ("voltage", "voltage_v"),
                ("act_power", "power_w"),
            ):
                if (value := _number(status.get(f"{phase}_{suffix}"))) is not None:
                    data[f"{phase}_{target}"] = value
        if (value := _number(status.get("total_act_power"))) is not None:
            data["power_w"] = value
    return data


def normalize_snapshot(snapshot: ShellySnapshot) -> tuple[list[dict[str, Any]], dict[str, float], dict[str, str]]:
    components: list[dict[str, Any]] = []
    metrics: dict[str, float] = {}
    units: dict[str, str] = {}
    unit_map = {
        "power_w": "W",
        "voltage_v": "V",
        "current_a": "A",
        "energy_wh": "Wh",
        "temperature_c": "°C",
    }
    for key, raw in sorted(snapshot.status.items()):
        if not isinstance(raw, dict) or (component := normalize_component(key, raw)) is None:
            continue
        components.append(component)
        safe_key = key.replace(":", "_")
        for metric, value in component.items():
            base_metric = metric[2:] if len(metric) > 2 and metric[1] == "_" else metric
            if base_metric in unit_map and isinstance(value, int | float):
                metric_id = f"{safe_key}_{metric}"
                metrics[metric_id] = float(value)
                units[metric_id] = unit_map[base_metric]
    return components, metrics, units


class DeviceSession:
    def __init__(
        self,
        config: DeviceConfig,
        client: ShellyClientProtocol,
        entry: dict[str, Any],
        snapshot: ShellySnapshot,
    ) -> None:
        self.config = config
        self.client = client
        self.entry = entry
        self.snapshot_data = snapshot
        self.queue: asyncio.Queue[tuple[str, dict[str, Any] | None]] = asyncio.Queue(
            maxsize=MAX_NOTIFICATION_QUEUE
        )
        self.task: asyncio.Task[None] | None = None
        self.last_success = datetime.now(tz=UTC)
        self.last_sequence: int | None = None
        self.seen_events: deque[str] = deque(maxlen=MAX_EVENT_DEDUP)
        self.reconcile_requested = asyncio.Event()
        self.connected = True
        self.notification_epoch = 0
        self.queue_saturations = 0
        self.dropped_notifications = 0

    @property
    def config_id(self) -> str:
        return str(self.entry["config_id"])

    def notify(self, method: str, params: dict[str, Any] | None) -> None:
        try:
            self.queue.put_nowait((method, params))
        except asyncio.QueueFull:
            self.queue_saturations += 1
            while not self.queue.empty():
                try:
                    self.queue.get_nowait()
                    self.dropped_notifications += 1
                except asyncio.QueueEmpty:
                    break
            self.reconcile_requested.set()

    def _publish(self, snapshot: ShellySnapshot) -> None:
        components, metrics, units = normalize_snapshot(snapshot)
        now = utc_now()
        state = {
            "connected": True,
            "available": True,
            "stale": False,
            "config_id": self.config_id,
            "device_id": self.entry["device_id"],
            "model": self.entry["model"],
            "generation": self.entry["generation"],
            "firmware": self.entry["firmware"],
            "components": components,
            "sampled_at": now,
        }
        registry.update_state(self.config_id, state, device_id=str(self.entry["device_id"]))
        self.last_success = datetime.now(tz=UTC)
        was_connected = self.connected
        self.connected = True
        if not was_connected:
            append_runtime_event("shelly.device.recovered", self.entry, {"recovered_at": now}, deliver=True)
        schedule_telemetry_delivery(
            process_state=runtime.process_state,
            telemetry_client=telemetry,
            auth_context=runtime.auth,
            config_id=self.config_id,
            device_id=str(self.entry["device_id"]),
            container_id=self.entry.get("container_id"),
            metrics=metrics,
            units=units,
        )

    async def verified_snapshot(self) -> ShellySnapshot:
        snapshot = await self.client.snapshot()
        if device_mac(snapshot.device_info) != self.entry["mac"]:
            raise ShellyIdentityError("resolved host now identifies a different Shelly device")
        return snapshot

    async def reconcile(self) -> ShellySnapshot:
        snapshot = await self.verified_snapshot()
        self.snapshot_data = snapshot
        self._publish(snapshot)
        return snapshot

    def _mark_unavailable(self, reason: str) -> None:
        previous = registry.state_snapshots.get(self.config_id, {}).get("state", {})
        was_connected = self.connected
        self.connected = False
        registry.update_state(
            self.config_id,
            {
                **previous,
                "connected": False,
                "available": False,
                "stale": bool(previous.get("sampled_at")),
                "reason": reason,
                "last_failure_at": utc_now(),
            },
            device_id=str(self.entry["device_id"]),
        )
        if was_connected:
            append_runtime_event(
                "shelly.device.unavailable", self.entry, {"reason": reason}, severity="warning", deliver=True
            )

    async def _handle_notification(self, method: str, params: dict[str, Any] | None) -> None:
        if is_ws_closed(method):
            self._mark_unavailable("websocket_disconnected")
            raise ShellyClientError("websocket disconnected")
        if not isinstance(params, dict):
            self.reconcile_requested.set()
            return
        sequence = params.get("seq")
        if isinstance(sequence, int):
            if self.last_sequence is not None and sequence <= self.last_sequence:
                return
            if self.last_sequence is not None and sequence > self.last_sequence + 1:
                self.reconcile_requested.set()
            self.last_sequence = sequence
        if method == "NotifyFullStatus":
            self.snapshot_data = ShellySnapshot(
                self.snapshot_data.device_info,
                self.snapshot_data.config,
                params,
                self.snapshot_data.methods,
            )
            self._publish(self.snapshot_data)
        elif method == "NotifyStatus":
            merged = merge_status(self.snapshot_data.status, params)
            self.snapshot_data = ShellySnapshot(
                self.snapshot_data.device_info,
                self.snapshot_data.config,
                merged,
                self.snapshot_data.methods,
            )
            self._publish(self.snapshot_data)
        elif method == "NotifyEvent":
            events = params.get("events")
            if not isinstance(events, list):
                return
            for event in events:
                if not isinstance(event, dict):
                    continue
                component = str(event.get("component") or "")
                event_name = str(event.get("event") or "")
                if component_type(component) != "input" or not event_name:
                    if event_name in {"config_changed", "component_added", "component_removed"}:
                        self.reconcile_requested.set()
                    continue
                token = f"{component}:{event_name}:{event.get('ts')}"
                if token in self.seen_events:
                    continue
                self.seen_events.append(token)
                append_runtime_event(
                    "shelly.input.event",
                    self.entry,
                    {"component": component, "event": event_name},
                    deliver=True,
                )

    async def run(self) -> None:
        delay = 1.0
        while self.config_id in runtime_configs:
            try:
                if not self.connected:
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 60.0)
                    await self._reconnect()
                    delay = 1.0
                timeout = min(
                    self.config.reconcile_interval_seconds,
                    max(1.0, self.config.stale_after_seconds / 2),
                )
                try:
                    method, params = await asyncio.wait_for(self.queue.get(), timeout=timeout)
                    await self._handle_notification(method, params)
                except TimeoutError:
                    self.reconcile_requested.set()
                if self.reconcile_requested.is_set():
                    self.reconcile_requested.clear()
                    await self.reconcile()
                delay = 1.0
            except asyncio.CancelledError:
                raise
            # This is the background-task isolation boundary: malformed device
            # payloads must make this session unavailable, not kill its loop.
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning(
                    "Shelly session loop failed for config %s: %s",
                    self.config_id,
                    type(exc).__name__,
                )
                self._mark_unavailable("reconciliation_failed")
                self.notification_epoch += 1
                while not self.queue.empty():
                    self.queue.get_nowait()
                await self.client.close()

    async def _reconnect(self) -> None:
        epoch = self.notification_epoch
        accepted = False

        def callback(method: str, params: dict[str, Any] | None) -> None:
            if accepted and epoch == self.notification_epoch:
                self.notify(method, params)

        await self.client.connect(callback)
        await self.reconcile()
        self.last_sequence = None
        accepted = True

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            self.task = None
        await self.client.close()


async def apply_config(config: DeviceConfig) -> None:
    config_id = str(config.config_id or config.id)
    async with config_lock(config_id):
        await _apply_config_locked(config_id, config)


async def _apply_config_locked(config_id: str, config: DeviceConfig) -> None:
    client = client_factory(config)
    holder: dict[str, DeviceSession] = {}

    def callback(method: str, params: dict[str, Any] | None) -> None:
        if (session := holder.get("session")) and session.notification_epoch == 0:
            session.notify(method, params)

    try:
        await client.connect(callback)
        snapshot = await client.snapshot()
        entry = make_entry(config, snapshot)
        existing = registry.get(config_id)
        if existing and existing.get("mac") != entry["mac"]:
            raise ShellyClientError("configuration target changed to a different physical device")
        session = DeviceSession(config, client, entry, snapshot)
        holder["session"] = session
        if old := sessions.pop(config_id, None):
            await old.close()
    except (asyncio.CancelledError, Exception):
        # The candidate is not yet registered, so batch cleanup cannot close it.
        holder.clear()
        await client.close()
        raise

    registry.set(config_id, entry)
    runtime_configs[config_id] = config
    sessions[config_id] = session
    session._publish(snapshot)
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"model": entry["model"], "generation": entry["generation"]},
    )
    session.task = asyncio.create_task(session.run(), name=f"shelly-{config_id}")


async def remove_config(config_id: str) -> bool:
    async with config_lock(config_id):
        runtime_configs.pop(config_id, None)
        if session := sessions.pop(config_id, None):
            await session.close()
        entry = registry.remove(config_id)
        if entry is None:
            return False
        append_runtime_event("runtime.config.removed", entry, {"model": entry.get("model")})
        return True


async def shutdown_runtime() -> None:
    for config_id in list(sessions):
        runtime_configs.pop(config_id, None)
        session = sessions.pop(config_id)
        await session.close()


async def reset_runtime_state() -> None:
    await shutdown_runtime()
    registry.entries.clear()
    registry.state_snapshots.clear()
    registry.recent_events.clear()
    config_locks.clear()


async def _refresh_all_state() -> None:
    for session in list(sessions.values()):
        await session.reconcile()


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)


async def _refresh(request: AutomationActionRequest) -> AutomationActionResult:
    config_id = str(request.config_id or "")
    async with config_lock(config_id):
        session = sessions.get(config_id)
        if session is None:
            return AutomationActionResult.failure("Unknown Shelly configuration.", retryable=False)
        try:
            snapshot = await asyncio.wait_for(session.reconcile(), timeout=10)
        except (ShellyClientError, RuntimeError, TimeoutError):
            return AutomationActionResult.failure("Shelly snapshot refresh failed.", retryable=True)
        return AutomationActionResult.success({"component_count": len(snapshot.status)})


async def _set_switch(request: AutomationActionRequest) -> AutomationActionResult:
    config_id = str(request.config_id or "")
    # Reserve time for the runtime to record the result before its own deadline.
    budget = COMMANDS["set_switch"]["timeout_ms"] / 1000 * 0.95
    deadline = asyncio.get_running_loop().time() + budget
    lock = config_lock(config_id)
    try:
        await asyncio.wait_for(lock.acquire(), timeout=budget)
    except TimeoutError:
        return AutomationActionResult.failure("Shelly configuration busy.", retryable=False)
    try:
        session = sessions.get(config_id)
        if session is None:
            return AutomationActionResult.failure("Unknown Shelly configuration.", retryable=False)
        channel = request.args.get("channel")
        on = request.args.get("on")
        if not isinstance(channel, int) or isinstance(channel, bool) or not isinstance(on, bool):
            return AutomationActionResult.failure("channel must be an integer and on must be boolean.", retryable=False)
        if channel not in session.config.allowed_switches:
            return AutomationActionResult.failure("Switch channel is not allowlisted.", retryable=False)
        key = f"switch:{channel}"
        try:
            async with asyncio.timeout_at(deadline):
                current = await asyncio.wait_for(session.verified_snapshot(), timeout=10)
        except (RuntimeError, OSError, ValueError):
            return AutomationActionResult.failure("Shelly target identity unverified.", retryable=False)
        if key not in current.status or "Switch.Set" not in current.methods:
            return AutomationActionResult.failure("Switch channel is not supported by this device.", retryable=False)
        dispatched = asyncio.Event()
        try:
            async with asyncio.timeout_at(deadline):
                snapshot = await session.client.set_switch(
                    channel, on, expected_mac=session.entry["mac"], on_dispatch=dispatched.set
                )
        except (RuntimeError, OSError, ValueError):
            if not dispatched.is_set():
                return AutomationActionResult.failure(
                    "Shelly target identity unverified.", retryable=False
                )
            return AutomationActionResult.failure(
                "Switch outcome is unknown; state reconciliation failed.",
                retryable=False,
                metadata={"delivery_status": "ambiguous"},
            )
        session.snapshot_data = snapshot
        session._publish(snapshot)
        observed = snapshot.status.get(key, {}).get("output")
        if observed is not on:
            return AutomationActionResult.failure("Switch did not reach the requested state.", retryable=False)
        return AutomationActionResult.success({"channel": channel, "on": on})
    finally:
        lock.release()


automations.action("refresh", label="Refresh Shelly snapshot")(_refresh)
automations.action("set_switch", label="Set allowlisted Shelly switch")(_set_switch)
