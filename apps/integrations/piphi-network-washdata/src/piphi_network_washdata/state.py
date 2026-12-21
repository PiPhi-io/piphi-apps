from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationActionResult,
    AutomationRegistry,
    CoreDeliveryError,
    CoreSourceUnavailableError,
    RuntimeAuthContext,
    SourceBinding,
    SourceTelemetryClient,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    schedule_telemetry_delivery,
)

from .contract import CAPABILITIES, COMMANDS
from .detector import abort_backlog, apply_points, utc
from .persistence import CycleState, CycleStore
from .runtime_auth import CORE_URL, Owner, check_config, digest, provisioned
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID,
    integration_name=INTEGRATION_NAME,
    version=INTEGRATION_VERSION,
    core_base_url=CORE_URL,
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
config_sync = starter.config_sync
source_client = SourceTelemetryClient(process_state=runtime.process_state, core_base_url=CORE_URL)
store: CycleStore | None = None
capabilities = CAPABILITIES
commands = COMMANDS
POLL_TICK = 0.25
MAX_POLL_TASKS = 4
MAX_BURST_PAGES = 8


@dataclass(slots=True)
class RuntimeData:
    owner: str | None = None
    actions: AutomationRegistry | None = None
    configs: dict[str, DeviceConfig] = field(default_factory=dict)
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    next_poll_at: dict[str, float] = field(default_factory=dict)
    burst_pages: dict[str, int] = field(default_factory=dict)
    failures: dict[str, int] = field(default_factory=dict)
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    config_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


runtime_data = RuntimeData()


def require_owner(expected: Owner | None = None) -> Owner:
    owner = provisioned()
    if (
        expected is not None
        and expected != owner
        or runtime_data.owner not in (None, owner.fingerprint)
        or runtime.auth.container_id not in ("", owner.container)
        or runtime.auth.internal_token not in ("", owner.token)
    ):
        raise HTTPException(503, "Runtime identity changed")
    runtime_data.owner = owner.fingerprint
    return owner


def get_store() -> CycleStore:
    global store
    require_owner()
    if store is None:
        store = CycleStore(os.getenv("PIPHI_WASHDATA_STATE_PATH", "./data/washdata-state.sqlite3"))
    return store


def owner_auth(owner: Owner) -> RuntimeAuthContext:
    return RuntimeAuthContext(container_id=owner.container, internal_token=owner.token)


def _now() -> datetime:
    return datetime.now(UTC)


def _fresh(sample: str | None, now: datetime, max_age: int) -> bool:
    if sample is None:
        return False
    return 0 <= (now - utc(datetime.fromisoformat(sample))).total_seconds() <= max_age


def cached_state(config_id: str, public: dict[str, Any]) -> dict[str, Any]:
    """Age the response copy, without racing a poll or publishing another reading."""
    entry = registry.get(config_id)
    if public.get("connected") and (
        not entry or not _fresh(public.get("last_sample_at"), _now(), entry["stale_after_seconds"])
    ):
        return {**public, "connected": False, "stale": True, "detector_status": "stale"}
    return public


def append_runtime_event(
    event_type: str, entry: dict[str, Any], payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    event = build_local_event_record(
        event_type=event_type,
        device=entry,
        payload=payload or {},
        source=INTEGRATION_ID,
        severity="info",
        ts=(payload or {}).get("started_at") or (payload or {}).get("finished_at"),
    )
    registry.append_event(event)
    return event


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail={"error": "unknown_configuration"})
    return entry


def _config_id(config: DeviceConfig) -> str:
    return str(config.config_id or config.id)


def _select_binding(bindings: list[SourceBinding], binding_key: str) -> SourceBinding:
    matches = [binding for binding in bindings if binding.binding_key == binding_key]
    if not matches:
        raise HTTPException(
            status_code=422, detail={"error": "source_binding_missing", "binding_key": binding_key}
        )
    if len(matches) != 1:
        raise HTTPException(
            status_code=409,
            detail={"error": "source_binding_ambiguous", "binding_key": binding_key},
        )
    return matches[0]


def _make_entry(config: DeviceConfig, binding: SourceBinding) -> dict[str, Any]:
    identity = build_runtime_identity(
        config, integration_id=config.integration_id or INTEGRATION_ID
    )
    config_id = _config_id(config)
    return {
        **identity,
        "config_id": config_id,
        "device_id": f"{INTEGRATION_ID}:{config_id}",
        "alias": config.alias,
        "binding_id": binding.binding_id,
        "binding_key": binding.binding_key,
        "canonical_device_id": binding.canonical_device_id,
        "stale_after_seconds": binding.stale_after_seconds,
        "config": {
            "id": config.id,
            "config_id": config_id,
            "container_id": config.container_id,
            "alias": config.alias,
            "binding_key": config.binding_key,
            "power_metric": config.power_metric,
            "start_threshold_w": config.start_threshold_w,
            "stop_threshold_w": config.stop_threshold_w,
            "start_debounce_samples": config.start_debounce_samples,
            "stop_debounce_samples": config.stop_debounce_samples,
            "poll_interval_seconds": config.poll_interval_seconds,
            "page_size": config.page_size,
        },
    }


def _publish_state(
    entry: dict[str, Any], state: CycleState, *, observed: bool = False
) -> dict[str, Any]:
    public = state.public()
    snapshot = registry.update_state(state.config_id, public, device_id=entry["device_id"])
    # Runtime Kit defaults to publication time, including on rehydrate and errors.
    snapshot["last_updated"] = entry["last_updated"] = state.last_sample_at
    if not observed and not state.stale:
        return public
    metrics = (
        {key: value for key, value in public.items() if value is not None}
        if observed and not state.stale
        else {key: public[key] for key in ("connected", "available", "stale", "detector_status")}
    )
    schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=owner_auth(require_owner()),
        config_id=state.config_id,
        device_id=str(entry["device_id"]),
        container_id=entry.get("container_id"),
        metrics=metrics,
        timestamp=state.last_sample_at if observed and not state.stale else None,
        units={
            "power_w": "W",
            "peak_power_w": "W",
            "cycle_energy_kwh": "kWh",
            "cycle_duration_s": "s",
        },
    )
    return public


async def apply_config(config: DeviceConfig) -> None:
    session = runtime_data
    owner = require_owner()
    check_config(config.model_dump(exclude_none=True), owner)
    config = DeviceConfig.model_validate(
        {
            **config.model_dump(include=set(DeviceConfig.model_fields)),
            "container_id": owner.container,
            "integration_id": owner.installation or None,
        }
    )
    config_id = _config_id(config)
    previous = registry.get(config_id)
    bindings = await source_client.list_bindings(
        consumer_config_id=config_id,
        auth_context=owner_auth(owner),
        container_id=config.container_id,
    )
    binding = _select_binding(
        [b for b in bindings if b.consumer_config_id == config_id], config.binding_key
    )
    entry = _make_entry(config, binding)
    async with session.config_lock:
        if session is not runtime_data or registry.get(config_id) is not previous:
            raise HTTPException(409, "Configuration changed")
        require_owner(owner)
        db = get_store()
        existing = db.load(config_id)
        if existing is not None and (not existing.binding_key or not existing.canonical_device_id):
            raise HTTPException(status_code=409, detail={"error": "source_ownership_unknown"})
        if existing is not None and (
            existing.binding_id != binding.binding_id
            or existing.canonical_device_id != binding.canonical_device_id
            or existing.binding_key != binding.binding_key
            or existing.owner_container not in (None, owner.container)
            or existing.installation not in (None, owner.installation)
        ):
            raise HTTPException(status_code=409, detail={"error": "source_binding_changed"})
        state = existing or CycleState(
            config_id=config_id,
            binding_id=binding.binding_id,
            binding_key=binding.binding_key,
            canonical_device_id=binding.canonical_device_id,
        )
        detector_config = digest(config.model_dump(mode="json"))
        if state.detector_config and state.detector_config != detector_config:
            state.replay_scope = uuid4().hex
            abort_backlog(state)
            state.stale = True
            state.detector_status = "stale"
        state.detector_config = detector_config
        if binding.source_status != "active":
            abort_backlog(state)
            state.stale = True
            state.detector_status = "unavailable"
            state.source_error = "source_unavailable"
        elif (
            not state.stale
            and not state.backlog_size
            and not _fresh(state.last_sample_at, _now(), binding.stale_after_seconds)
        ):
            state.break_continuity()
            state.stale = True
            state.detector_status = "stale"
        state.owner_container = owner.container
        state.installation = owner.installation
        entry["replay_scope"] = state.replay_scope
        db.save(state)
        runtime_data.configs[config_id] = config
        runtime_data.locks.setdefault(config_id, asyncio.Lock())
        runtime_data.next_poll_at[config_id] = 0
        runtime_data.burst_pages.pop(config_id, None)
        runtime_data.failures.pop(config_id, None)
        registry.set(config_id, entry)
        _publish_state(entry, state)
    append_runtime_event("runtime.config.applied", entry, {"binding_key": binding.binding_key})


def check_removal(config_id: str) -> bool:
    owner = require_owner()
    current = get_store().load(config_id)
    if current is None and registry.get(config_id) is None:
        return False
    if (
        current is None
        or current.owner_container != owner.container
        or current.installation != owner.installation
    ):
        raise HTTPException(409, "Configuration ownership changed")
    return True


async def remove_config(config_id: str) -> bool:
    async with runtime_data.config_lock:
        if not check_removal(config_id):
            return False
        get_store().delete(config_id)
        runtime_data.configs.pop(config_id, None)
        runtime_data.locks.pop(config_id, None)
        runtime_data.next_poll_at.pop(config_id, None)
        runtime_data.burst_pages.pop(config_id, None)
        runtime_data.failures.pop(config_id, None)
        entry = registry.remove(config_id)
    if entry is not None:
        append_runtime_event("runtime.config.removed", entry)
    return True


def _schedule_poll(config_id: str, *, more: bool = False, failed: bool = False) -> None:
    delay = runtime_data.configs[config_id].poll_interval_seconds
    if failed:
        count = min(10, runtime_data.failures.get(config_id, 0) + 1)
        runtime_data.failures[config_id] = count
        runtime_data.burst_pages.pop(config_id, None)
        delay = min(300.0, delay * 2 ** (count - 1))
    else:
        runtime_data.failures.pop(config_id, None)
        pages = runtime_data.burst_pages.get(config_id, 0) + 1
        if more and pages < MAX_BURST_PAGES:
            runtime_data.burst_pages[config_id] = pages
            delay = POLL_TICK
        else:
            runtime_data.burst_pages.pop(config_id, None)
    runtime_data.next_poll_at[config_id] = time.monotonic() + delay


def _mark_failure(
    config_id: str, entry: dict[str, Any], state: CycleState, status: str, error: str
) -> dict[str, Any]:
    previous = state.detector_status
    _schedule_poll(config_id, failed=True)
    abort_backlog(state)
    state.stale = True
    state.detector_status = status
    state.source_error = error
    get_store().save(state)
    public = _publish_state(entry, state)
    if previous != status:
        append_runtime_event("detector.degraded", entry, {"status": status, "error": error})
    return {**public, "observed": False, "processed_event_count": 0, "has_more": False}


async def refresh_config(config_id: str) -> dict[str, Any]:
    owner = require_owner()
    entry = get_entry_or_404(config_id)
    config = runtime_data.configs.get(config_id)
    if config is None:
        raise HTTPException(status_code=409, detail={"error": "configuration_unavailable"})
    async with runtime_data.locks.setdefault(config_id, asyncio.Lock()):

        def check_current() -> None:
            require_owner(owner)
            if registry.get(config_id) is not entry:
                raise HTTPException(status_code=409, detail={"error": "configuration_changed"})

        check_current()
        db = get_store()
        current = db.load(config_id)
        if current is None:
            raise HTTPException(status_code=409, detail={"error": "durable_state_missing"})
        if (current.owner_container, current.installation, current.replay_scope) != (
            owner.container,
            owner.installation,
            entry["replay_scope"],
        ):
            raise HTTPException(409, "Configuration ownership changed")
        try:
            page = await source_client.read_telemetry(
                binding_id=current.binding_id,
                cursor=current.next_cursor,
                limit=config.page_size,
                auth_context=owner_auth(owner),
                container_id=config.container_id,
            )
        except CoreSourceUnavailableError:
            check_current()
            return _mark_failure(config_id, entry, current, "unavailable", "source_unavailable")
        except CoreDeliveryError as exc:
            check_current()
            return _mark_failure(config_id, entry, current, "degraded", type(exc).__name__)

        check_current()
        if (page.binding_id, page.canonical_device_id) != (
            current.binding_id,
            current.canonical_device_id,
        ):
            return _mark_failure(config_id, entry, current, "binding_changed", "source_mismatch")
        now = _now()
        max_age = entry["stale_after_seconds"]
        source_stale = (
            page.stale
            or page.latest_collected_at is None
            or (now - utc(page.latest_collected_at)).total_seconds() > max_age
        )
        known = db.processed_ids(config_id, (point.event_id for point in page.points))
        stalled = page.has_more and (
            page.next_cursor == current.next_cursor
            or not any(p.event_id not in known for p in page.points)
        )
        updated, accepted_ids, domain_events = apply_points(
            current,
            page.points,
            config,
            already_processed=known,
            now=now,
            stale_after_seconds=max_age,
            has_more=page.has_more,
            source_stale=source_stale or stalled,
        )
        prior_status = current.detector_status
        if not updated.backlog_size and (
            source_stale or not _fresh(updated.last_sample_at, now, max_age)
        ):
            updated.stale = True
            updated.break_continuity()
        observed = not updated.stale and updated.last_sample_at != current.last_sample_at
        updated.detector_status = "stale" if updated.stale else "healthy"
        updated.source_error = None
        db.commit_page(updated, accepted_ids, page.next_cursor)
        public = cached_state(config_id, _publish_state(entry, updated, observed=observed))
        if (
            prior_status != "healthy"
            and observed
            and (current.last_sample_at or current.source_error or current.next_cursor)
        ):
            append_runtime_event("detector.recovered", entry)
        elif prior_status != "stale" and updated.detector_status == "stale":
            append_runtime_event("detector.degraded", entry, {"status": "stale"})
        for event_type, payload in domain_events:
            append_runtime_event(event_type, entry, payload)
        _schedule_poll(config_id, more=page.has_more, failed=stalled)
        return {
            **public,
            "has_more": page.has_more,
            "processed_event_count": len(accepted_ids),
            "observed": observed,
        }


async def poll_sources() -> None:
    session = runtime_data
    active: dict[str, asyncio.Task] = {}

    async def one_page(key: str, entry: dict) -> None:
        if registry.get(key) is not entry or session is not runtime_data:
            return
        try:
            await refresh_config(key)
        except Exception:  # noqa: BLE001 - isolate failed monitors and throttle retries.
            if registry.get(key) is entry and session is runtime_data:
                _schedule_poll(key, failed=True)

    try:
        while session is runtime_data:
            await asyncio.sleep(POLL_TICK)
            active = {key: task for key, task in active.items() if not task.done()}
            now = time.monotonic()
            # Oldest deadline first: a deep backlog cannot jump ahead of a
            # waiting monitor. Never queue behind a manual read on the same lock.
            for key in sorted(session.next_poll_at, key=session.next_poll_at.__getitem__):
                if len(active) >= MAX_POLL_TASKS or session.next_poll_at[key] > now:
                    break
                entry = registry.get(key)
                if entry and key not in active and not session.locks[key].locked():
                    active[key] = asyncio.create_task(one_page(key, entry))
    finally:
        for task in active.values():
            task.cancel()
        await asyncio.gather(*active.values(), return_exceptions=True)


def scoped_actions() -> AutomationRegistry:
    require_owner()
    if runtime_data.actions is not None:
        return runtime_data.actions
    automations = AutomationRegistry(
        idempotency_store=SQLiteAutomationIdempotencyStore(
            os.getenv("PIPHI_AUTOMATION_LEDGER_PATH", "./data/automation-actions.sqlite3")
        )
    )
    session = runtime_data

    async def refresh_handler(request):
        target = request.target if isinstance(request.target, dict) else {}
        config_id = str(request.config_id or target.get("config_id") or "")
        if not config_id:
            raise HTTPException(status_code=422, detail={"error": "config_id_required"})
        entry = registry.get(config_id)
        if (
            session is not runtime_data
            or not entry
            or entry["replay_scope"] != request.replay_scope
        ):
            return AutomationActionResult.failure("Configuration changed", retryable=True)
        try:
            result = await refresh_config(config_id)
        except Exception:  # noqa: BLE001 - never persist SDK exception text in a receipt.
            return AutomationActionResult.failure("Refresh failed", retryable=True)
        if not result["observed"]:
            return AutomationActionResult.failure("No new source power observation", retryable=True)
        return AutomationActionResult(
            status="success",
            metadata={"intent": request.intent},
            result={
                "command": "refresh",
                "config_id": config_id,
                "state": result,
            },
        )

    automations.action("refresh", label=str(COMMANDS["refresh"]["description"]))(refresh_handler)

    runtime_data.actions = automations
    return automations


async def _refresh_all_state() -> None:
    ids = list(registry.ids())
    results = [await refresh_config(config_id) for config_id in ids]
    if not results or not all(result["observed"] for result in results):
        raise RuntimeError("No new source power observation for every configuration")


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
