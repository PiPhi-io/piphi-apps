from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .bridge_models import MqttSettings, PermitJoinResponse, redact_mqtt_server

PermitJoinCall = Callable[..., Awaitable[PermitJoinResponse]]


class PermitJoinController:
    """Keep commissioning bounded and close it after failure, timeout, or restart."""

    def __init__(self, state_path: str | Path | None = None) -> None:
        self.state_path = Path(
            state_path
            or os.getenv("PIPHI_PERMIT_JOIN_STATE_PATH", "/app/data/permit-join-state.json")
        )
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._completed: dict[str, PermitJoinResponse] = {}

    async def execute(
        self,
        *,
        operation_id: str,
        mqtt: MqttSettings,
        value: bool,
        duration: int,
        device: str | None,
        call: PermitJoinCall,
        dry_run: bool = False,
    ) -> PermitJoinResponse:
        async with self._lock:
            if dry_run:
                return await call(value=value, time=duration, device=device, dry_run=True)
            if operation_id in self._completed:
                return self._completed[operation_id]
            if value:
                await self._cancel_and_close(mqtt, call)
            try:
                result = await call(value=value, time=duration, device=device, dry_run=dry_run)
            except Exception:
                if value:
                    with suppress(Exception):
                        await call(value=False, time=1, device=device, dry_run=dry_run)
                raise
            if not result.ok:
                if value:
                    with suppress(Exception):
                        await call(value=False, time=1, device=device, dry_run=dry_run)
                return result
            self._completed[operation_id] = result
            if len(self._completed) > 256:
                self._completed.pop(next(iter(self._completed)))
            if value:
                self._persist_active(operation_id, mqtt, device, duration)
                self._task = asyncio.create_task(
                    self._close_after(duration, mqtt=mqtt, call=call, device=device)
                )
            else:
                await self._cancel_timer()
                self._clear_state()
            return result

    async def recover(self, mqtt: MqttSettings, call: PermitJoinCall) -> bool:
        if not self.state_path.exists():
            return False
        await self.close(mqtt, call)
        return True

    async def close(self, mqtt: MqttSettings, call: PermitJoinCall) -> None:
        async with self._lock:
            self._completed.clear()
            await self._cancel_and_close(mqtt, call)

    async def _cancel_timer(self) -> None:
        task = self._task
        self._task = None
        if task and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _cancel_and_close(self, mqtt: MqttSettings, call: PermitJoinCall) -> None:
        await self._cancel_timer()
        if self.state_path.exists():
            active = json.loads(self.state_path.read_text(encoding="utf-8"))
            if (
                not isinstance(active, dict)
                or active.get("base_topic") != mqtt.base_topic
                or active.get("server") not in (None, redact_mqtt_server(mqtt.server))
            ):
                raise ValueError("Commissioning window belongs to a different MQTT binding")
            result = await call(value=False, time=1, device=active.get("device"), dry_run=False)
            if not result.ok:
                raise RuntimeError("Commissioning close was not acknowledged")
            self._clear_state()

    async def _close_after(
        self,
        duration: int,
        *,
        mqtt: MqttSettings,
        call: PermitJoinCall,
        device: str | None,
    ) -> None:
        try:
            await asyncio.sleep(duration)
            result = await call(value=False, time=1, device=device, dry_run=False)
            if result.ok:
                self._clear_state()
        finally:
            self._task = None

    def _persist_active(
        self, operation_id: str, mqtt: MqttSettings, device: str | None, duration: int
    ) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "operation_id": operation_id,
            "base_topic": mqtt.base_topic,
            "server": redact_mqtt_server(mqtt.server),
            "device": device,
            "expires_at": (datetime.now(UTC) + timedelta(seconds=duration)).isoformat(),
        }
        temporary = self.state_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
        os.chmod(temporary, 0o600)
        temporary.replace(self.state_path)

    def _clear_state(self) -> None:
        with suppress(FileNotFoundError):
            self.state_path.unlink()


permit_join_controller = PermitJoinController()


@dataclass(frozen=True)
class RemovalIntent:
    """A single attempt. A pending reservation may already have reached the bridge."""

    operation_id: str
    transaction_id: str
    base_topic: str
    bridge_id: str
    config_id: str
    ieee: str
    generation: int

    @property
    def binding(self) -> tuple[str, str, str, int]:
        return self.bridge_id, self.config_id, self.ieee, self.generation

    def reserve(self, ledger: Path) -> str | None:
        """Only a freshly committed reservation authorizes one dispatch."""
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS removal_intents (
                    operation_id TEXT PRIMARY KEY, transaction_id TEXT UNIQUE NOT NULL,
                    base_topic TEXT NOT NULL, bridge_id TEXT NOT NULL, config_id TEXT NOT NULL,
                    ieee TEXT NOT NULL, generation INTEGER NOT NULL, outcome TEXT NOT NULL,
                    UNIQUE (bridge_id, ieee, generation)
                )
            """)
            previous = db.execute(
                "SELECT base_topic, bridge_id, config_id, ieee, generation, outcome "
                "FROM removal_intents WHERE operation_id=?", (self.operation_id,),
            ).fetchone()
            if previous:
                if previous[:-1] != (self.base_topic, *self.binding):
                    return "conflict"
                return previous[-1]
            # A fresh operation ID cannot bypass an unresolved attempt, even after rejoin.
            if db.execute(
                "SELECT 1 FROM removal_intents WHERE bridge_id=? AND ieee=? "
                "AND (generation >= ? OR outcome != 'bridge_ok')",
                (self.bridge_id, self.ieee, self.generation),
            ).fetchone():
                return "conflict"
            db.execute(
                "INSERT INTO removal_intents VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')",
                (self.operation_id, self.transaction_id, self.base_topic, *self.binding),
            )
        return None

    def record_response(self, ledger: Path, *, bridge_ok: bool) -> str:
        outcome = "bridge_ok" if bridge_ok else "bridge_error"
        with closing(sqlite3.connect(ledger)) as db, db:
            updated = db.execute(
                "UPDATE removal_intents SET outcome=? WHERE operation_id=? "
                "AND transaction_id=? AND outcome='pending'",
                (outcome, self.operation_id, self.transaction_id),
            )
            if updated.rowcount != 1:
                raise RuntimeError("Removal reservation lost")
        return outcome
