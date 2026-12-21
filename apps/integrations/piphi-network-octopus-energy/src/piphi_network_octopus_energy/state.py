from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import UTC, datetime
from typing import Any
from weakref import WeakKeyDictionary

import httpx
from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationRegistry,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    schedule_telemetry_delivery,
)

from .contract import CAPABILITIES, COMMANDS
from .persistence import RuntimeStore
from .schemas import DeviceConfig
from .settings import (
    INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION,
    CONTAINER_ID, INSTALLED_ID, config_identity, matches_scope, reject_legacy_provider, scope_ready,
)
from .tariffs import TariffRates, fetch_rates, normalize_codes

logger = logging.getLogger(__name__)
MAX_CONFIGS = 32
MAX_CONCURRENT_REFRESHES = 4
MAX_BACKGROUND_TASKS = 32


def _require_scope() -> None:
    reject_legacy_provider()
    if not scope_ready():
        raise HTTPException(503, "runtime identity unavailable")


class RefreshLedger(SQLiteAutomationIdempotencyStore):
    """Older receipts lack installation identity or may contain simulated rates."""

    def __init__(self, path):
        super().__init__(path)
        self._claims: WeakKeyDictionary[asyncio.Task, dict[str, str]] = WeakKeyDictionary()

    @staticmethod
    def _receipt(key: str) -> str:
        _require_scope()
        return json.dumps(["octopus-v3", INSTALLED_ID, CONTAINER_ID, key])

    async def get(self, key):
        reject_legacy_provider()
        if not scope_ready():
            return None
        return await super().get(self._receipt(key))

    async def claim(self, key):
        receipt = self._receipt(key)
        if not await super().claim(receipt):
            return False
        # The SDK finalizes in the dispatch task. Pin its original scope across awaits.
        self._claims.setdefault(asyncio.current_task(), {})[key] = receipt
        return True

    def _take_claim(self, key: str) -> str:
        receipt = self._claims.get(asyncio.current_task(), {}).pop(key, None)
        if receipt is None:
            raise RuntimeError("Cannot finalize an unclaimed refresh")
        return receipt

    async def put(self, key, result):
        await super().put(self._take_claim(key), result)

    async def release(self, key):
        await super().release(self._take_claim(key))


class RefreshActions(AutomationRegistry):
    async def dispatch(self, request, *, idempotency_key=None):
        _require_scope()
        return await super().dispatch(request, idempotency_key=idempotency_key)


reject_legacy_provider()
starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
config_sync = starter.config_sync
automations = RefreshActions(
    idempotency_store=RefreshLedger(
        os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3")
    )
)
capabilities = CAPABILITIES
commands = COMMANDS

UTC_NOW = lambda: datetime.now(UTC)
_config_lock = asyncio.Lock()
_refresh_slots = asyncio.Semaphore(MAX_CONCURRENT_REFRESHES)
_background_tasks: set[asyncio.Task[Any]] = set()


def _store() -> RuntimeStore:
    return RuntimeStore(os.getenv("PIPHI_OCTOPUS_STATE_PATH", "./data/octopus-runtime.json"))


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    _require_scope()
    config = config.model_copy(update={"container_id": CONTAINER_ID, "integration_id": INSTALLED_ID})
    identity = build_runtime_identity(config, integration_id=INSTALLED_ID, container_id=CONTAINER_ID)
    _product, _tariff, region = normalize_codes(config.product_code, config.tariff_code)
    return {
        **identity,
        "host": "api.octopus.energy",
        "alias": config.alias,
        "region": region,
        "config": config.model_dump(mode="json"),
    }


def append_runtime_event(
    event_type: str,
    device: dict[str, Any],
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    reject_legacy_provider()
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


def _state_for(config_id: str) -> dict[str, Any]:
    value = registry.state_snapshots.get(config_id, {}).get("state", {})
    return dict(value) if isinstance(value, dict) else {}


def _persist(*, excluding: str | None = None) -> None:
    reject_legacy_provider()
    entries: dict[str, Any] = {}
    for config_id, entry in registry.entries.items():
        if config_id == excluding:
            continue
        entries[config_id] = {
            "config": entry["config"],
            "state": _state_for(config_id),
        }
    _store().save(entries)


def restore_persisted_state() -> int:
    """Restore public configuration and last-good values without a network call."""
    reject_legacy_provider()
    if not scope_ready():
        return 0
    restored = 0
    for config_id, saved in _store().load()["entries"].items():
        if not isinstance(saved, dict):
            continue
        try:
            raw = saved.get("config")
            if not isinstance(raw, dict):
                raise ValueError("invalid persisted config")
            # Older model dumps included null defaults for omitted optional IDs.
            supplied = {k: v for k, v in raw.items() if v is not None}
            if not matches_scope(supplied) or config_identity(supplied) != config_id:
                raise ValueError("invalid persisted scope")
            config = DeviceConfig.model_validate(raw)
            entry = make_entry(config)
        except (TypeError, ValueError):
            logger.warning("octopus_persisted_entry_rejected config_id=%s", config_id)
            continue
        entry["next_poll_at"] = time.monotonic()
        registry.set(config_id, entry)
        state = saved.get("state") if isinstance(saved.get("state"), dict) else {}
        if state:
            state = {**state, "connected": False, "data_stale": True, "reason": "restored_last_good"}
        registry.update_state(config_id, state, device_id=entry["device_id"])
        restored += 1
    return restored


def _successful_state(rates: TariffRates, attempted_at: datetime) -> dict[str, Any]:
    state: dict[str, Any] = {
        "connected": True,
        "current_rate": rates.current_p_kwh,
        "current_valid_from": rates.current_valid_from,
        "current_valid_to": rates.current_valid_to,
        "fetched_at": rates.fetched_at or attempted_at.isoformat(),
        "last_fetch_attempt_at": attempted_at.isoformat(),
        "data_stale": False,
        "stale_age_seconds": 0,
    }
    if rates.next_p_kwh is not None:
        state.update(
            next_rate=rates.next_p_kwh,
            next_valid_from=rates.next_valid_from,
            next_valid_to=rates.next_valid_to,
        )
    return state


async def _fetch(config: DeviceConfig, attempted_at: datetime) -> TariffRates:
    reject_legacy_provider()
    async with _refresh_slots:
        _require_scope()
        return await fetch_rates(config.product_code, config.tariff_code, now=attempted_at)


def _tariff_identity(config: DeviceConfig) -> tuple[str, str]:
    product, tariff, _region = normalize_codes(config.product_code, config.tariff_code)
    return product, tariff


async def apply_config(config: DeviceConfig) -> None:
    """Validate upstream first, then atomically install or replace one config."""
    async with _config_lock:
        _require_scope()
        if not matches_scope(config.model_dump(exclude_none=True)):
            raise HTTPException(403, "invalid runtime scope")
        config_id = str(config.config_id or config.id)
        for existing_id, existing in registry.entries.items():
            if existing_id == config_id:
                continue
            if _tariff_identity(DeviceConfig.model_validate(existing["config"])) == _tariff_identity(config):
                raise HTTPException(status_code=409, detail="This tariff and region are already configured")
        reconfigured = config_id in registry.entries
        if not reconfigured and len(registry.ids()) >= MAX_CONFIGS:
            raise HTTPException(status_code=409, detail="Maximum configured tariff count reached")
        attempted_at = UTC_NOW()
        try:
            rates = await _fetch(config, attempted_at)
        except (httpx.HTTPError, TypeError, ValueError) as exc:
            logger.warning("octopus_config_validation_failed error=%s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="Octopus tariff validation failed") from exc

        reject_legacy_provider()
        entry = make_entry(config)
        state = _successful_state(rates, attempted_at)
        entry["latest_metrics"] = dict(state)
        entry["next_poll_at"] = time.monotonic() + config.poll_interval_seconds
        registry.set(entry["config_id"], entry)
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        _persist()
        _schedule_telemetry(entry, state)
        append_runtime_event(
            "runtime.config.applied",
            entry,
            {"region": entry["region"], "reconfigured": reconfigured},
        )


def _schedule_telemetry(entry: dict[str, Any], metrics: dict[str, Any]) -> None:
    reject_legacy_provider()
    task = schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=runtime.auth,
        config_id=str(entry["config_id"]),
        device_id=str(entry["device_id"]),
        container_id=entry.get("container_id"),
        metrics={key: value for key, value in metrics.items() if value is not None},
        units={"current_rate": "p/kWh", "next_rate": "p/kWh"},
    )
    if task is None:
        return
    if len(_background_tasks) >= MAX_BACKGROUND_TASKS:
        task.cancel()
        logger.warning("octopus_telemetry_task_limit_reached")
        return
    _background_tasks.add(task)

    def completed(done: asyncio.Task[Any]) -> None:
        _background_tasks.discard(done)
        if not done.cancelled() and done.exception() is not None:
            logger.warning("octopus_telemetry_delivery_failed error=%s", type(done.exception()).__name__)

    task.add_done_callback(completed)


async def refresh_entry(entry: dict[str, Any]) -> dict[str, Any]:
    _require_scope()
    config = DeviceConfig.model_validate(entry["config"])
    attempted_at = UTC_NOW()
    try:
        rates = await _fetch(config, attempted_at)
    except (httpx.HTTPError, TypeError, ValueError) as exc:
        _require_scope()
        logger.warning(
            "octopus_tariff_refresh_failed config_id=%s error=%s",
            entry["config_id"],
            type(exc).__name__,
        )
        previous = _state_for(entry["config_id"])
        stale_age_seconds = None
        try:
            fetched = datetime.fromisoformat(str(previous.get("fetched_at")))
            if fetched.tzinfo is not None:
                stale_age_seconds = max(0, int((attempted_at - fetched.astimezone(UTC)).total_seconds()))
        except ValueError:
            pass
        state = {
            **previous,
            "connected": False,
            "data_stale": True,
            "stale_age_seconds": stale_age_seconds,
            "last_fetch_attempt_at": attempted_at.isoformat(),
            "reason": "tariff_fetch_failed",
        }
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        _persist()
        return state
    _require_scope()
    state = _successful_state(rates, attempted_at)
    registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
    entry["latest_metrics"] = dict(state)
    entry["next_poll_at"] = time.monotonic() + config.poll_interval_seconds
    _persist()
    _schedule_telemetry(entry, state)
    return state


async def poll_tariffs() -> None:
    """Poll due configs with fixed concurrency and no unbounded task creation."""
    while True:
        await asyncio.sleep(5)
        now = time.monotonic()
        due = [entry for entry in list(registry.entries.values()) if entry.get("next_poll_at", 0) <= now]
        for offset in range(0, len(due), MAX_CONCURRENT_REFRESHES):
            batch = due[offset : offset + MAX_CONCURRENT_REFRESHES]
            await asyncio.gather(*(refresh_entry(entry) for entry in batch))


async def remove_config(config_id: str) -> bool:
    async with _config_lock:
        _require_scope()
        entry = registry.get(config_id)
        if entry is None:
            return False
        # A failed atomic replace must leave the entry and its last-good state retryable.
        _persist(excluding=config_id)
        registry.remove(config_id)
        append_runtime_event("runtime.config.removed", entry, {"region": entry.get("region")})
        return True


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():
        async def handler(request, *, _command_name=command_name):
            target = getattr(request, "target", None)
            target = target if isinstance(target, dict) else {}
            config_id = str(request.config_id or target.get("config_id") or "")
            entry = registry.get(config_id)
            if entry is None:
                raise ValueError("Unknown configured tariff")
            state = await refresh_entry(entry)
            if not state.get("connected"):
                raise RuntimeError("Tariff rates are unavailable")
            event = append_runtime_event(
                "runtime.command.received",
                entry,
                {"command": _command_name, "device_id": entry["device_id"], "entity_id": request.entity_id},
            )
            return {
                "event": event,
                "command": _command_name,
                "device_id": entry["device_id"],
                "config_id": config_id,
                "current_rate": state["current_rate"],
            }

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


_register_automation_actions()


async def _refresh_all_state() -> None:
    await asyncio.gather(
        *(refresh_entry(entry) for entry in list(registry.entries.values()))
    )


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
