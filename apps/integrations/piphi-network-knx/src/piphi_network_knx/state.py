from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationActionResult,
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
)

from .contract import CAPABILITIES, COMMANDS
from .protocol import KnxClient, KnxNotSentError, KnxOutcomeUnknownError, XknxClient
from .runtime_auth import identity, scoped_json
from .schemas import DatapointConfig, DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION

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
ClientFactory = Callable[
    [DeviceConfig, Callable[[str, Any], None], Callable[[bool], None]], KnxClient
]
UtcClock = Callable[[], datetime]


@dataclass(slots=True)
class Session:
    config: DeviceConfig
    entry: dict[str, Any]
    client: KnxClient
    values: dict[str, Any] = field(default_factory=dict)
    updated_at: dict[str, str] = field(default_factory=dict)
    stale_datapoints: set[str] = field(default_factory=set)
    last_connected: bool = True


class KnxSessionManager:
    def __init__(
        self,
        client_factory: ClientFactory = XknxClient,
        clock: UtcClock | None = None,
    ) -> None:
        self.client_factory = client_factory
        self.clock = clock or (lambda: datetime.now(UTC))
        self.sessions: dict[str, Session] = {}
        self._lock = asyncio.Lock()
        self._pending_endpoints: set[tuple[str, int]] = set()
        self._pending_config_ids: set[str] = set()
        self._staleness_task: asyncio.Task[None] | None = None
        self.startup_complete = False
        self.persistence_path = Path(os.getenv("PIPHI_KNX_CONFIG_PATH", "./data/knx-configs.json"))

    async def apply(self, config: DeviceConfig, *, persist: bool = True) -> None:
        owner, _ = identity()
        if config.container_id is not None and config.container_id != owner:
            raise PermissionError("foreign KNX configuration")
        config = config.model_copy(update={"container_id": owner})
        endpoint = (config.host, config.port)
        async with self._lock:
            if config.id in self._pending_config_ids:
                raise HTTPException(
                    status_code=409,
                    detail="this configuration already has a lifecycle operation in progress",
                )
            duplicate = next(
                (
                    session
                    for config_id, session in self.sessions.items()
                    if config_id != config.id
                    and (session.config.host, session.config.port) == endpoint
                ),
                None,
            )
            if duplicate is not None or endpoint in self._pending_endpoints:
                raise HTTPException(
                    status_code=409,
                    detail="this KNX/IP endpoint is already owned by another configuration",
                )
            self._pending_endpoints.add(endpoint)
            self._pending_config_ids.add(config.id)
        entry = make_entry(config)
        client = self.client_factory(
            config,
            lambda datapoint_id, value: self._value_received(config.id, datapoint_id, value),
            lambda connected: self._connection_changed(config.id, connected),
        )
        try:
            await client.start()
        except asyncio.CancelledError:
            await client.stop()
            async with self._lock:
                self._pending_endpoints.discard(endpoint)
                self._pending_config_ids.discard(config.id)
            raise
        except Exception as exc:
            await client.stop()
            async with self._lock:
                self._pending_endpoints.discard(endpoint)
                self._pending_config_ids.discard(config.id)
            raise HTTPException(
                status_code=422,
                detail={"error": "knx_connection_failed", "message": str(exc)},
            ) from exc

        candidate = Session(
            config=config,
            entry=entry,
            client=client,
            last_connected=client.connected,
        )
        old_session: Session | None
        try:
            async with self._lock:
                old_session = self.sessions.get(config.id)
                if persist:
                    prospective = {
                        config_id: session.config for config_id, session in self.sessions.items()
                    }
                    prospective[config.id] = config
                    self._persist_configs(prospective.values())
                self.sessions[config.id] = candidate
                registry.set(config.id, entry)
                self._publish_state(candidate)
                self._pending_endpoints.discard(endpoint)
                self._pending_config_ids.discard(config.id)
        except (OSError, asyncio.CancelledError) as exc:
            async with self._lock:
                self._pending_endpoints.discard(endpoint)
                self._pending_config_ids.discard(config.id)
            await client.stop()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise HTTPException(
                status_code=500,
                detail={"error": "config_persistence_failed"},
            ) from exc
        if old_session is not None:
            await old_session.client.stop()
        append_runtime_event(
            "gateway.online",
            entry,
            {"transport": config.transport, "datapoint_count": len(config.datapoints)},
        )
        for datapoint in config.datapoints:
            if datapoint.read_on_init:
                try:
                    await client.read(datapoint)
                except Exception as exc:
                    append_runtime_event(
                        "datapoint.read_failed",
                        entry,
                        {"datapoint_id": datapoint.id, "error": type(exc).__name__},
                        severity="warning",
                    )

    async def remove(self, config_id: str, *, persist: bool = True) -> bool:
        async with self._lock:
            if config_id in self._pending_config_ids:
                raise HTTPException(
                    status_code=409,
                    detail="this configuration has a lifecycle operation in progress",
                )
            session = self.sessions.get(config_id)
            if session is None:
                return False
            if persist:
                remaining = [
                    item.config
                    for current_id, item in self.sessions.items()
                    if current_id != config_id
                ]
                try:
                    self._persist_configs(remaining)
                except OSError as exc:
                    raise HTTPException(
                        status_code=500,
                        detail={"error": "config_persistence_failed"},
                    ) from exc
            self.sessions.pop(config_id)
            entry = registry.remove(config_id)
        await session.client.stop()
        append_runtime_event("runtime.config.removed", entry or session.entry)
        return True

    async def stop_all(self) -> None:
        self.startup_complete = False
        await self.stop_staleness_monitor()
        sessions = list(self.sessions.values())
        self.sessions.clear()
        self._pending_endpoints.clear()
        self._pending_config_ids.clear()
        _registry_for_owner.cache_clear()
        await asyncio.gather(*(item.client.stop() for item in sessions), return_exceptions=True)

    async def restore(self) -> None:
        if not self.persistence_path.exists():
            return
        try:
            payload = scoped_json(self.persistence_path.read_bytes(), *identity())
            configs = [DeviceConfig.model_validate(item) for item in payload.get("configs", [])]
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return
        for config in configs:
            try:
                await self.apply(config, persist=False)
            except HTTPException:
                continue

    def start_staleness_monitor(self) -> None:
        if self._staleness_task is None or self._staleness_task.done():
            self._staleness_task = asyncio.create_task(
                self._monitor_staleness(), name="knx-staleness-monitor"
            )

    async def stop_staleness_monitor(self) -> None:
        if self._staleness_task is None:
            return
        self._staleness_task.cancel()
        await asyncio.gather(self._staleness_task, return_exceptions=True)
        self._staleness_task = None

    async def _monitor_staleness(self) -> None:
        while True:
            await asyncio.sleep(5)
            self.check_staleness()

    def check_staleness(self, now: datetime | None = None) -> None:
        observed_at = now or self.clock()
        for session in self.sessions.values():
            for datapoint in session.config.datapoints:
                updated_at = session.updated_at.get(datapoint.id)
                if updated_at is None or datapoint.id in session.stale_datapoints:
                    continue
                age = observed_at - datetime.fromisoformat(updated_at)
                if age.total_seconds() <= datapoint.stale_after_seconds:
                    continue
                session.stale_datapoints.add(datapoint.id)
                append_runtime_event(
                    "datapoint.stale",
                    session.entry,
                    {"datapoint_id": datapoint.id, "age_seconds": int(age.total_seconds())},
                    severity="warning",
                )
            self._publish_state(session)

    def get(self, config_id: str) -> Session:
        session = self.sessions.get(config_id)
        if session is None:
            raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
        if session.config.container_id != identity()[0]:
            raise HTTPException(status_code=403, detail="invalid session scope")
        return session

    async def read(self, config_id: str, datapoint_id: str) -> dict[str, Any]:
        session = self.get(config_id)
        datapoint = self._datapoint(session, datapoint_id)
        await session.client.read(datapoint)
        return {"accepted": True, "datapoint_id": datapoint_id}

    async def write(self, config_id: str, datapoint_id: str, value: Any) -> dict[str, Any]:
        session = self.get(config_id)
        datapoint = self._datapoint(session, datapoint_id)
        if not session.config.allow_writes or not datapoint.writable:
            raise HTTPException(status_code=403, detail="datapoint is not write-allowlisted")
        try:
            await session.client.write(datapoint, value)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except KnxNotSentError as exc:
            append_runtime_event(
                "telegram.write_rejected",
                session.entry,
                {"datapoint_id": datapoint.id, "outcome": "not_sent"},
                severity="warning",
            )
            raise HTTPException(
                status_code=429,
                detail={"error": "write_not_sent", "message": str(exc)},
            ) from exc
        except (KnxOutcomeUnknownError, ConnectionError, RuntimeError, TimeoutError) as exc:
            append_runtime_event(
                "telegram.write_failed",
                session.entry,
                {"datapoint_id": datapoint.id, "outcome": "unknown"},
                severity="warning",
            )
            raise HTTPException(
                status_code=503,
                detail={"error": "write_outcome_unknown", "message": str(exc)},
            ) from exc
        append_runtime_event(
            "telegram.write_accepted",
            session.entry,
            {"datapoint_id": datapoint.id, "feedback_pending": True},
        )
        return {
            "accepted": True,
            "datapoint_id": datapoint.id,
            "feedback_pending": True,
        }

    def entities(self) -> list[dict[str, Any]]:
        self.check_staleness()
        result: list[dict[str, Any]] = []
        for session in self.sessions.values():
            for datapoint in session.config.datapoints:
                command_ids = ["read_datapoint"]
                if datapoint.writable and session.config.allow_writes:
                    command_ids.append("write_datapoint")
                quality = self._quality(session, datapoint)
                result.append(
                    {
                        "id": _datapoint_entity_id(session, datapoint),
                        "name": datapoint.name,
                        "config_id": session.entry["config_id"],
                        "device_id": session.entry["device_id"],
                        "entity_type": datapoint.entity_type,
                        "capabilities": [
                            "connected",
                            "datapoint_value",
                            "datapoint_stale",
                            *command_ids,
                        ],
                        "available_commands": [
                            {"id": item, "label": item.replace("_", " ").title(), "kind": "action"}
                            for item in command_ids
                        ],
                        "state": {
                            "value": session.values.get(datapoint.id),
                            "available": session.client.connected,
                            "quality": quality,
                            "stale": datapoint.id in session.stale_datapoints,
                            "updated_at": session.updated_at.get(datapoint.id),
                            "dpt": datapoint.dpt,
                            "unit": _unit_for(datapoint),
                        },
                    }
                )
        return result

    def _quality(self, session: Session, datapoint: DatapointConfig) -> str:
        updated_at = session.updated_at.get(datapoint.id)
        if updated_at is None:
            return "uninitialized"
        if datapoint.id in session.stale_datapoints:
            return "stale"
        return "fresh"

    def diagnostics(self) -> dict[str, Any]:
        self.check_staleness()
        return {
            "sessions": [
                {
                    "session_number": index,
                    "connected": session.client.connected,
                    "transport": session.config.transport,
                    "datapoint_count": len(session.config.datapoints),
                    "initialized_datapoints": len(session.values),
                    "writes_enabled": session.config.allow_writes,
                    "stale_datapoint_count": len(session.stale_datapoints),
                    "degraded_reason": (
                        "gateway_disconnected"
                        if not session.client.connected
                        else "datapoint_stale"
                        if session.stale_datapoints
                        else None
                    ),
                }
                for index, session in enumerate(self.sessions.values(), start=1)
            ]
        }

    def _datapoint(self, session: Session, datapoint_id: str) -> DatapointConfig:
        datapoint = next(
            (item for item in session.config.datapoints if item.id == datapoint_id), None
        )
        if datapoint is None:
            raise HTTPException(status_code=404, detail=f"unknown datapoint_id={datapoint_id}")
        return datapoint

    def _value_received(self, config_id: str, datapoint_id: str, value: Any) -> None:
        session = self.sessions.get(config_id)
        if session is None:
            return
        previous = session.values.get(datapoint_id)
        recovered = datapoint_id in session.stale_datapoints
        session.stale_datapoints.discard(datapoint_id)
        session.values[datapoint_id] = value
        session.updated_at[datapoint_id] = self.clock().isoformat()
        self._publish_state(session)
        if previous is not None and previous != value:
            append_runtime_event(
                "datapoint.changed",
                session.entry,
                {"datapoint_id": datapoint_id, "value": value},
            )
        if recovered:
            append_runtime_event(
                "datapoint.recovered",
                session.entry,
                {"datapoint_id": datapoint_id},
            )

    def _connection_changed(self, config_id: str, connected: bool) -> None:
        session = self.sessions.get(config_id)
        if session is None:
            return
        if session.last_connected == connected:
            return
        session.last_connected = connected
        self._publish_state(session)
        append_runtime_event(
            "gateway.online" if connected else "gateway.offline",
            session.entry,
        )

    def _publish_state(self, session: Session) -> None:
        registry.update_state(
            session.config.id,
            {
                "connected": session.client.connected,
                "transport": session.config.transport,
                "datapoints": session.values.copy(),
                "updated_at": session.updated_at.copy(),
                "stale_datapoints": sorted(session.stale_datapoints),
                "config_id": session.entry["config_id"],
            },
            device_id=session.entry["device_id"],
        )

    def _persist_configs(self, configs: Iterable[DeviceConfig]) -> None:
        self.persistence_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.persistence_path.with_suffix(".tmp")
        payload = {
            "schema_version": 1,
            "container_id": identity()[0],
            "configs": [config.model_dump(mode="json", exclude_none=True) for config in configs],
        }
        temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(self.persistence_path)


def _unit_for(datapoint: DatapointConfig) -> str | None:
    return {"5.001": "%", "9.001": "°C"}.get(str(datapoint.dpt))


def _datapoint_entity_id(session: Session, datapoint: DatapointConfig) -> str:
    """Derive a stable, topology-redacted identity from installation and group semantics."""
    identity = f"{session.entry['device_id']}\0{datapoint.state_address}\0{datapoint.dpt}"
    suffix = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return f"{session.entry['device_id']}:knx-{suffix}"


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "alias": config.alias,
    }


def append_runtime_event(
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
    *,
    severity: str = "info",
) -> dict[str, Any]:
    event = build_local_event_record(
        event_type=event_type,
        device=device,
        payload=payload or {},
        source=INTEGRATION_ID,
        severity=severity,
    )
    registry.append_event(event)
    return event


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"unknown config_id={config_id}")
    return entry


manager = KnxSessionManager()


async def apply_config(config: DeviceConfig) -> None:
    await manager.apply(config)


async def remove_config(config_id: str) -> bool:
    return await manager.remove(config_id)


class OwnerLedger(SQLiteAutomationIdempotencyStore):
    """Never namespace away an earlier physical write claim, even across upgrades."""

    def __init__(self, path: str, owner: str) -> None:
        super().__init__(path)
        self.owner = owner

    async def get(self, key: str) -> AutomationActionResult | None:
        result = await super().get(key)
        if result is None:
            return None
        metadata = result.metadata.copy()
        # A dispatching claim, a legacy receipt, and a foreign result all fence
        # the original key. None grants permission to disclose or resend.
        if metadata.pop("knx_ledger_owner", None) != self.owner:
            raise HTTPException(
                status_code=409,
                detail={"error": "manual_review_required", "retryable": False},
            )
        return result.model_copy(update={"metadata": metadata})

    async def put(self, key: str, result: AutomationActionResult) -> None:
        metadata = {**result.metadata, "knx_ledger_owner": self.owner}
        await super().put(key, result.model_copy(update={"metadata": metadata}))


def automation_registry() -> AutomationRegistry:
    # Opening the durable ledger creates files; never do this at ASGI import.
    owner, _ = identity()
    path = os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3")
    return _registry_for_owner(owner, str(Path(path).expanduser().resolve()))


@lru_cache(maxsize=1)
def _registry_for_owner(owner: str, path: str) -> AutomationRegistry:
    automations = AutomationRegistry(idempotency_store=OwnerLedger(path, owner))

    async def read_handler(request: Any) -> dict[str, Any]:
        target = request.target if isinstance(request.target, dict) else {}
        config_id = str(request.config_id or target.get("config_id") or "")
        datapoint_id = str(request.args.get("datapoint_id") or request.entity_id or "")
        return await manager.read(config_id, datapoint_id)

    async def write_handler(request: Any) -> dict[str, Any]:
        target = request.target if isinstance(request.target, dict) else {}
        config_id = str(request.config_id or target.get("config_id") or "")
        datapoint_id = str(request.args.get("datapoint_id") or request.entity_id or "")
        if "value" not in request.args:
            raise HTTPException(status_code=422, detail="value is required")
        return await manager.write(config_id, datapoint_id, request.args["value"])

    automations.action("read_datapoint", label="Read datapoint")(read_handler)
    automations.action("write_datapoint", label="Write datapoint")(write_handler)
    return automations
