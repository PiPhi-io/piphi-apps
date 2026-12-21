from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import sqlite3
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import wraps
from typing import Any
from weakref import WeakValueDictionary

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationRegistry,
    RuntimeConfigSnapshot,
    SQLiteAutomationIdempotencyStore,
    build_local_event_record,
    build_runtime_identity,
    build_sync_response,
    create_runtime_starter,
    schedule_telemetry_delivery,
)

from .contract import CAPABILITIES, COMMANDS
from .composite_model import normalize_composites
from .modbus_tcp import ModbusTCPClient, read_holding_register, validate_write_target, write_guard
from .modbus_model import entity_response, normalize_snapshot
from .profile_codec import profile_hash
from .runtime_auth import managed_credentials
from . import pulse_journal, removal_journal
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION
from .sidecar_client import ModbusSidecarClient, SidecarError
from .security import redact, sign_profile_digest, verify_profile_trust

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
point_models: dict[str, list[dict[str, Any]]] = {}
composite_models: dict[str, list[dict[str, Any]]] = {}
sidecar_clients: dict[str, ModbusSidecarClient] = {}
sidecar_replay: dict[str, dict[str, Any]] = {}
sidecar_client_factory: Callable[[], ModbusSidecarClient] = ModbusSidecarClient
tcp_clients: dict[str, ModbusTCPClient] = {}
tcp_client_factory: Callable[..., ModbusTCPClient] = ModbusTCPClient


pending_pulse_resets = pulse_journal.pending_pulse_resets
_busy_targets: set[str] = set()
# Fail closed even if the journal could not be written or disappears mid-attempt.
_removal_holds: set[str] = set()
_inflight_snapshots: dict[object, tuple[set[str], int]] = {}


def _generation_floor(config_id: str) -> int | None:
    generations = [generation for ids, generation in _inflight_snapshots.values() if config_id in ids]
    current = config_sync.process_state.current_generation
    if current is not None:
        generations.append(current)
    return max(generations, default=None)


def pending_removal_ids() -> set[str]:
    try:
        return _removal_holds.union(removal_journal.pending())
    except (OSError, sqlite3.Error, removal_journal.RemovalHeld):
        raise HTTPException(503, detail={"error": "modbus_journal_unavailable", "retryable": True}) from None


def snapshot_baseline():
    try:
        return removal_journal.owner_key(), dict(registry.entries), removal_journal.fences()
    except (OSError, sqlite3.Error):
        raise HTTPException(503, detail={"error": "modbus_journal_unavailable", "retryable": True}) from None


# One runtime event loop. Only full inventories share this gate; commands
# and individual configuration changes retain their per-target reservations.
_snapshot_locks: WeakValueDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakValueDictionary()
# A durable floor alone cannot distinguish a verified empty inventory from
# an empty registry during boot. Only a completed inventory establishes this.
_verified_inventory: tuple[str, int] | None = None


def snapshot_lock() -> asyncio.Lock:
    # A contended asyncio.Lock is bound to its runtime's loop.
    return _snapshot_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())


async def reconcile_snapshot(snapshot: RuntimeConfigSnapshot):
    owner = removal_journal.owner_key()
    async with snapshot_lock():
        if owner != removal_journal.owner_key():
            raise TargetConflict("modbus_owner_changed")
        return await reconcile_locked(snapshot)


def _digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _review_digest(snapshot: RuntimeConfigSnapshot) -> str:
    # Hash the typed profiles explicitly: the SDK base snapshot annotates
    # them as RuntimeConfig, which can otherwise drop Modbus-specific fields.
    data = snapshot.model_dump(mode="json", exclude={"configs"})
    data["configs"] = [config.model_dump(mode="json") for config in snapshot.configs]
    return _digest(data)


def _restored_profile(config: DeviceConfig, fence: removal_journal.Fence | None) -> DeviceConfig:
    # Core's push explicitly materializes the SDK's device_id fallback. A
    # saved row may omit it. Only supply that same ID when the original
    # authorization proves it, preserving older implicit-ID authorizations.
    if config.device_id is None and fence and fence.authorized_profile:
        explicit = config.model_copy(update={"device_id": config.id})
        if removal_journal.fingerprint(explicit) == fence.authorized_profile:
            return explicit
    return config


def _matches_profile(snapshot: RuntimeConfigSnapshot, config: DeviceConfig, entry: dict[str, Any]) -> bool:
    expected = make_entry(config)
    if any(entry.get(field) != expected[field] for field in (
        "device_id", "container_id", "integration_id", "host",
    )):
        return False
    actual = entry.get("config", {})
    excluded = set()
    if entry.get("restored_from_core"):
        # The fixed Modbus client does not consume service discovery. Only
        # allow the two mirrored Core injections to be absent on pull. Never
        # project the original request used for the durable receipt digest.
        names = {"services", "service_bindings"}
        envelope = snapshot.model_extra or {}
        bindings = envelope.get("services")
        if (names.isdisjoint(actual) and isinstance(bindings, dict) and bindings
                and all(obj.get(name) == bindings for obj in (envelope, config.model_extra or {})
                        for name in names)):
            excluded = names
        if actual.get("device_id") is None and config.device_id == config.id:
            config = config.model_copy(update={"device_id": None})
    return (entry.get("verified_profile") == _digest(config.model_dump(mode="json", exclude=excluded))
            and actual == config.model_dump(exclude=excluded | {"api_key"}))


def _matches_inventory(snapshot: RuntimeConfigSnapshot, owner: str) -> bool:
    ids = {config.id for config in snapshot.configs}
    if (len(ids) != len(snapshot.configs) or ids != set(registry.ids())
            or ids.intersection(snapshot.deleted_config_ids) or pending_removal_ids()):
        return False
    fences = removal_journal.fences()
    if any(key not in ids and fence.authorized_profile for key, fence in fences.items()):
        return False
    for config in snapshot.configs:
        key = config.id
        entry = registry.get(key)
        if (not entry or entry.get("owner_key") != owner or entry.get("config_id") != key
                or not _matches_profile(snapshot, config, entry)):
            return False
        fence = fences.get(key)
        if fence and fence.authorized_profile != removal_journal.fingerprint(config):
            return False
        if config.transport in {"rtu_sidecar", "ascii_sidecar"}:
            client = sidecar_clients.get(key)
            if not client or not fence or not fence.binding:
                return False
            try:
                removal_journal.validate(removal_journal.Reservation(
                    key, owner, fence.authorized_profile, fence.revision, fence.binding,
                ), client)
            except removal_journal.RemovalHeld:
                return False
        elif ((config.points and key not in tcp_clients)
              or (entry.get("journaled") and not fence)
              or (fence and fence.binding != removal_journal.LOCAL)):
            return False
    return True


async def reconcile_locked(snapshot: RuntimeConfigSnapshot, *, startup=None):
    global _verified_inventory
    owner = removal_journal.owner_key()
    try:
        decision = removal_journal.snapshot_decision(owner)
        durable = decision.generation if decision else None
        current = config_sync.process_state.current_generation
        if current is None:
            _verified_inventory = None
        if durable is not None and (current is None or durable > current):
            current = config_sync.mark_generation(durable)
        generation = snapshot.generation
        if (startup is None and generation is not None and generation == current == durable
                and _verified_inventory == (owner, generation)
                and decision.fingerprint == _review_digest(snapshot)
                and _matches_inventory(snapshot, owner)):
            ids = [config.id for config in snapshot.configs]
            return build_sync_response(
                status="synced", container_id=snapshot.container_id, reason=snapshot.reason,
                generation=generation, applied=ids, active_config_ids=ids, removed=[],
                metadata={"current_generation": generation, "applied_count": len(ids),
                          "removed_count": 0, "idempotent": True},
            )
        if ((generation is not None and current is not None and generation <= current)
                or (startup is None and generation is None and durable is not None)):
            return config_sync.build_stale_response(snapshot=snapshot, active_config_ids=registry.ids())

        reviewed = _review_digest(snapshot) if generation is not None else None
        if startup is not None:
            _, _, fences = startup
            snapshot = snapshot.model_copy(update={"configs": [
                _restored_profile(config, fences.get(config.id)) for config in snapshot.configs
            ]})
        result = await _apply_inventory(snapshot, startup=startup)
        if generation is not None:
            try:
                if (result.applied != [config.id for config in snapshot.configs]
                        or not _matches_inventory(snapshot, owner)):
                    reviewed = None
                removal_journal.commit_snapshot(owner, generation, reviewed)
                _verified_inventory = (owner, generation) if reviewed else None
            except (HTTPException, OSError, sqlite3.Error, OverflowError, removal_journal.RemovalHeld):
                # The SDK marks the generation before returning. No other
                # snapshot can observe it until the durable commit succeeds.
                config_sync.process_state.current_generation = current
                raise
        elif startup is not None and durable is not None:
            _verified_inventory = (owner, durable) if _matches_inventory(snapshot, owner) else None
        return result
    except (OSError, sqlite3.Error, OverflowError, removal_journal.RemovalHeld):
        raise HTTPException(503, "modbus_inventory_not_committed") from None


async def _apply_inventory(snapshot: RuntimeConfigSnapshot, *, startup=None):
    """Recheck each target after any preceding sibling may have yielded."""
    owner, entries, fences = startup or snapshot_baseline()
    if owner != removal_journal.owner_key():
        raise TargetConflict("modbus_owner_changed")
    pending = pending_removal_ids()
    incoming = set()
    accepted = []
    published = {}
    for config in snapshot.configs:
        key = make_entry(config)["config_id"]
        if key in incoming or config.id != key:
            # The kit uses id for both its diff and its applied-ID receipt.
            raise TargetConflict("ambiguous_modbus_target")
        incoming.add(key)
        if key in pending:
            if startup is None:
                raise TargetConflict("modbus_removal_pending")
            continue
        fence = fences.get(key)
        if fence and fence.authorized_profile != removal_journal.fingerprint(config):
            if (startup is not None or snapshot.generation is None or fence.generation is None
                    or snapshot.generation <= fence.generation):
                continue
        accepted.append(config)

    def unchanged(key):
        return (owner == removal_journal.owner_key() and registry.get(key) is entries.get(key)
                and removal_journal.fences().get(key) == fences.get(key))

    async def apply_one(config):
        key = make_entry(config)["config_id"]
        try:
            if not unchanged(key):
                raise TargetConflict("stale_modbus_snapshot")
            await apply_config(config)
            published[key] = registry.get(key)
            if startup is not None:
                published[key]["restored_from_core"] = True
        except (ValueError, HTTPException, SidecarError, OSError) as exc:
            if startup is None:
                if isinstance(exc, (SidecarError, OSError)):
                    raise HTTPException(503, "modbus_activation_failed") from None
                if isinstance(exc, ValueError):
                    raise TargetConflict("modbus_activation_rejected") from None
                raise
            logger.warning("modbus_startup_target_held")

    async def remove_one(key):
        if not unchanged(key):
            raise TargetConflict("stale_modbus_snapshot")
        return await remove_config(key)

    authorized = {key for key, fence in fences.items() if fence.authorized_profile is not None}
    missing = (set(entries) | pending | authorized).difference(incoming)
    marker = object()
    if snapshot.generation is not None:
        if any(
            key in missing and key not in pending and fences[key].generation is not None
            and snapshot.generation <= fences[key].generation
            for key in authorized
        ):
            raise TargetConflict("conflicting_modbus_omission")
        # A tombstone is still a participant in every later full inventory.
        # Persist its omission before the kit advances generation or replies.
        omitted = {
            key: fence for key, fence in fences.items()
            if key not in incoming and key not in missing
            and (fence.generation is None or snapshot.generation > fence.generation)
        }
        if omitted:
            try:
                removal_journal.advance_omissions(owner, omitted, snapshot.generation)
            except (OSError, sqlite3.Error, removal_journal.RemovalHeld):
                raise HTTPException(503, "modbus_omission_not_committed") from None
        _inflight_snapshots[marker] = (set(incoming) | missing, snapshot.generation)
    try:
        if startup is not None:
            # A failed pending retry must not prevent unrelated Core devices
            # from starting. A present stale row is never a retry instruction.
            for key in sorted(missing):
                try:
                    await remove_one(key)
                except (HTTPException, TargetConflict):
                    logger.warning("modbus_startup_cleanup_held")
            missing.clear()
        result = await config_sync.apply_snapshot(
            snapshot=snapshot.model_copy(update={"configs": accepted}),
            active_config_ids=sorted(missing),
            apply_config=apply_one,
            remove_config=remove_one,
            get_active_config_ids=registry.ids,
        )
        # The kit records every returning callback. An earlier target may have
        # been retired/replaced while a later sibling awaited its probe.
        if startup is None:
            result.applied = [
                key for key, entry in published.items()
                if entry is not None and registry.get(key) is entry and key not in _removal_holds
            ]
            result.metadata["applied_count"] = len(result.applied)
        return result
    finally:
        _inflight_snapshots.pop(marker, None)


class TargetConflict(ValueError):
    """The requested registry entry is busy or no longer current."""


@contextmanager
def _exclusive_target(config_id: str):
    # Recovery, configuration changes and pulses all run on the runtime loop.
    # Never queue a pulse behind a change to its sidecar mapping.
    if config_id in _busy_targets:
        raise TargetConflict("modbus_target_busy")
    _busy_targets.add(config_id)
    try:
        yield
    finally:
        _busy_targets.remove(config_id)


def configured_poll_groups(config: DeviceConfig) -> list[dict[str, Any]]:
    assigned = {
        point_id for group in config.poll_groups for point_id in group.point_ids
    }
    groups = [
        {
            "id": group.id,
            "point_ids": list(group.point_ids),
            "interval_seconds": group.interval_seconds,
            "priority": group.priority,
        }
        for group in config.poll_groups
    ]
    remaining = [point.id for point in config.points if point.id not in assigned]
    if remaining or not config.points:
        groups.append(
            {
                "id": "default",
                "point_ids": remaining,
                "interval_seconds": (
                    config.poll_interval_seconds
                    if config.poll_interval_seconds is not None
                    else (15 if config.points else 300)
                ),
                "priority": 0,
            }
        )
    return groups


def _jittered_delay(config: DeviceConfig, delay: float) -> float:
    spread = delay * config.poll_jitter_percent / 100
    return max(0.1, delay + random.uniform(-spread, spread))


def initialize_poll_schedule(
    entry: dict[str, Any], config: DeviceConfig, *, now: float | None = None
) -> None:
    current = time.monotonic() if now is None else now
    entry["poll_schedule"] = {
        group["id"]: {
            **group,
            "next_poll_at": (
                None
                if group["interval_seconds"] == 0
                else current + _jittered_delay(config, group["interval_seconds"])
            ),
            "consecutive_failures": 0,
        }
        for group in configured_poll_groups(config)
    }


def make_entry(config: DeviceConfig) -> dict[str, Any]:
    identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
    return {
        **identity,
        "host": config.host,
        "alias": config.alias,
        "config": config.model_dump(exclude={"api_key"}),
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
    if not config.container_id:
        config = config.model_copy(update={"container_id": managed_credentials()[0] or None})
    entry = make_entry(config)
    config_id = str(entry["config_id"])
    with _exclusive_target(config_id):
        if config_id in pending_removal_ids():
            raise TargetConflict("modbus_removal_pending")
        entry["owner_key"] = removal_journal.owner_key()
        fence = removal_journal.fences().get(config_id)
        serial = config.transport in {"rtu_sidecar", "ascii_sidecar"}
        if not serial and (
            config_id in sidecar_clients or
            (fence and fence.authorized_profile and fence.binding != removal_journal.LOCAL)
        ):
            raise TargetConflict("explicit_serial_removal_required")
        entry["journaled"] = serial or fence is not None
        try:
            if await _apply_config(config, entry, fence):
                entry["verified_profile"] = _digest(config.model_dump(mode="json"))
        except (sqlite3.Error, removal_journal.RemovalHeld):
            raise HTTPException(503, "modbus_activation_held") from None


def verify_config_profile(config: DeviceConfig) -> None:
    if config.points:
        digest = profile_hash(
            profile_id=config.profile_id,
            profile_version=config.profile_version,
            profile_provenance=config.profile_provenance,
            points=config.points,
            semantic_bindings={
                "composites": [item.model_dump(mode="json") for item in config.composites],
                "coil_commands": [item.model_dump(mode="json") for item in config.coil_commands],
            },
        )
        verify_profile_trust(
            digest=digest,
            declared_digest=config.profile_sha256,
            signature=config.profile_signature,
        )


def _detach(config_id: str) -> None:
    point_models.pop(config_id, None)
    composite_models.pop(config_id, None)
    sidecar_clients.pop(config_id, None)
    sidecar_replay.pop(config_id, None)
    registry.remove(config_id)


async def _activate_serial(config, entry, client):
    """A crash at any point before authorization leaves a cleanup obligation."""
    key = entry["config_id"]
    payload = sidecar_config_payload(config)
    if entry["owner_key"] != removal_journal.owner_key():
        raise removal_journal.RemovalHeld()
    attempt = removal_journal.begin_activation(key, config, client, _generation_floor(key))
    _detach(key)
    _removal_holds.add(key)
    try:
        receipt = await client.configure(payload)
        if (not isinstance(receipt, dict) or receipt.get("status") != "configured"
                or receipt.get("config_id") != key or receipt.get("ok", True) is not True):
            raise SidecarError("invalid_serial_configuration_acknowledgement")
        snapshot = await client.snapshot(key)
        if (not isinstance(snapshot, dict) or snapshot.get("connected") is not True
                or snapshot.get("config_id", key) != key):
            raise ValueError("serial_configuration_probe_failed")
    except BaseException:
        # Only a verified cleanup may discharge the reservation after an
        # ambiguous provider outcome. Never authorize a failed probe.
        try:
            removal_journal.validate(attempt, client)
            await client.deconfigure(key)
            removal_journal.complete(attempt, client, _generation_floor(key))
            _removal_holds.discard(key)
        except (OSError, sqlite3.Error, SidecarError, removal_journal.RemovalHeld):
            logger.warning("modbus_activation_cleanup_pending config_id=%s", key)
        raise
    removal_journal.validate(attempt, client)
    removal_journal.authorize(key, config, attempt, _generation_floor(key))
    _removal_holds.discard(key)
    registry.set(key, entry)
    sidecar_clients[key] = client
    return snapshot


async def _apply_config(config: DeviceConfig, entry: dict[str, Any], fence: removal_journal.Fence | None) -> bool:
    """Return whether the published profile was verified for receipt replay."""
    verify_config_profile(config)
    config_id = str(entry["config_id"])
    if config.transport in {"rtu_sidecar", "ascii_sidecar"}:
        client = sidecar_client_factory()
        snapshot = await _activate_serial(config, entry, client)
        await sync_sidecar_entry(entry, client, snapshot=snapshot)
        sidecar_replay[config_id] = {
            "cursor": int(snapshot.get("latest_sequence") or 0),
            "stream_id": str(snapshot.get("stream_id") or ""),
            "dropped": int(snapshot.get("dropped_event_count") or 0),
        }
        previous_tcp = tcp_clients.pop(config_id, None)
        if previous_tcp is not None:
            await previous_tcp.close()
        append_runtime_event(
            "runtime.config.applied",
            entry,
            {"transport": config.transport, "alias": config.alias},
        )
        initialize_poll_schedule(entry, config)
        return True

    def authorize_local():
        if entry["owner_key"] != removal_journal.owner_key():
            raise removal_journal.RemovalHeld()
        if fence:
            removal_journal.authorize(config_id, config, fence, _generation_floor(config_id))

    if config.points:
        client = tcp_client_factory(
            config.host,
            timeout=config.response_timeout_seconds,
            inter_message_delay_ms=config.inter_message_delay_ms,
            transport=config.transport,
            tls_ca_certificate=config.tls_ca_certificate,
            tls_server_name=config.tls_server_name,
        )
        try:
            snapshot = await client.snapshot(config.points)
            if not any(
                point.get("quality") == "good" for point in snapshot.get("points", [])
            ):
                raise ValueError("network_configuration_probe_failed")
            authorize_local()
        except BaseException:
            await client.close()
            raise
        previous_tcp = tcp_clients.get(config_id)
        registry.set(config_id, entry)
        tcp_clients[config_id] = client
        _store_tcp_snapshot(entry, snapshot)
        if previous_tcp is not None:
            await previous_tcp.close()
        append_runtime_event(
            "runtime.config.applied",
            entry,
            {
                "transport": config.transport,
                "profile_id": config.profile_id,
                "alias": config.alias,
            },
        )
        initialize_poll_schedule(entry, config)
        return True
    reading = None
    if fence and config.register_address is not None:
        reading = await read_holding_register(
            config.host, config.register_address, config.unit_id if config.unit_id is not None else 1,
        )
    authorize_local()
    registry.set(config_id, entry)
    previous_tcp = tcp_clients.pop(config_id, None)
    if previous_tcp is not None:
        await previous_tcp.close()
    registry.update_state(
        config_id,
        {
            "connected": False,
            "host": config.host,
            "alias": config.alias,
            "config_id": entry["config_id"],
        },
        device_id=entry["device_id"],
    )
    verified = True
    if reading is not None:
        _publish_register(entry, reading.value)
    elif config.register_address is not None:
        # apply_config already owns this target.
        verified = (await _refresh_entry_locked(entry)).get("connected") is True
    append_runtime_event(
        "runtime.config.applied",
        entry,
        {"host": config.host, "alias": config.alias},
    )
    initialize_poll_schedule(entry, config)
    return verified


async def refresh_entry(entry: dict[str, Any]) -> dict[str, Any]:
    with _exclusive_target(str(entry["config_id"])):
        return await _refresh_entry_locked(entry)


def _require_current_entry(entry: dict[str, Any]) -> None:
    if registry.get(str(entry["config_id"])) is not entry:
        raise TargetConflict("stale_modbus_entry")


async def _refresh_entry_locked(entry: dict[str, Any]) -> dict[str, Any]:
    _require_current_entry(entry)
    if entry["config_id"] in pending_removal_ids():
        raise TargetConflict("modbus_removal_pending")
    config = DeviceConfig.model_validate(entry["config"])
    if config.transport in {"rtu_sidecar", "ascii_sidecar"}:
        client = sidecar_clients.get(str(entry["config_id"]))
        if client is None:
            client = sidecar_client_factory()
            sidecar_clients[str(entry["config_id"])] = client
        try:
            await replay_sidecar_events(entry, client)
            await client.refresh(str(entry["config_id"]))
            return await sync_sidecar_entry(entry, client)
        except (SidecarError, TypeError, ValueError) as exc:
            # A failed refresh may have yielded; never rebind a replaced entry.
            _require_current_entry(entry)
            try:
                snapshot = await _activate_serial(config, entry, client)
                recovered_state = await sync_sidecar_entry(entry, client, snapshot=snapshot)
                sidecar_replay[str(entry["config_id"])] = {
                    "cursor": int(snapshot.get("latest_sequence") or 0),
                    "stream_id": str(snapshot.get("stream_id") or ""),
                    "dropped": int(snapshot.get("dropped_event_count") or 0),
                }
                append_runtime_event(
                    "modbus.sidecar.recovered",
                    entry,
                    {"reason": "configuration_reapplied"},
                )
                return recovered_state
            except (SidecarError, TypeError, ValueError, sqlite3.Error, removal_journal.RemovalHeld):
                if registry.get(entry["config_id"]) is not entry:
                    return {"connected": False, "quality": "unavailable", "transport": config.transport}
            state = {
                "connected": False,
                "transport": config.transport,
                "quality": "unavailable",
                "last_error_code": type(exc).__name__,
            }
            registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
            return state
    if config.points:
        config_id = str(entry["config_id"])
        client = tcp_clients.get(config_id)
        if client is None:
            client = tcp_client_factory(
                config.host,
                timeout=config.response_timeout_seconds,
                inter_message_delay_ms=config.inter_message_delay_ms,
                transport=config.transport,
                tls_ca_certificate=config.tls_ca_certificate,
                tls_server_name=config.tls_server_name,
            )
            tcp_clients[config_id] = client
        return await sync_tcp_entry(entry, client)
    if config.register_address is None:
        state = {"connected": False, "reason": "register_address_missing"}
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        return state
    try:
        reading = await read_holding_register(
            config.host,
            config.register_address,
            config.unit_id if config.unit_id is not None else 1,
        )
    except (TimeoutError, OSError, ValueError, EOFError) as exc:
        logger.warning(
            "modbus_register_read_failed config_id=%s error=%s",
            entry["config_id"],
            type(exc).__name__,
        )
        state = {"connected": False, "reason": "register_read_failed"}
        registry.update_state(entry["config_id"], state, device_id=entry["device_id"])
        return state
    return _publish_register(entry, reading.value)


def _publish_register(entry: dict[str, Any], value: int) -> dict[str, Any]:
    metrics = {"connected": True, "holding_register_value": value}
    registry.update_state(entry["config_id"], metrics, device_id=entry["device_id"])
    task = schedule_telemetry_delivery(
        process_state=runtime.process_state,
        telemetry_client=telemetry,
        auth_context=runtime.auth,
        config_id=str(entry["config_id"]),
        device_id=str(entry["device_id"]),
        container_id=entry.get("container_id"),
        metrics=metrics,
        units={},
    )
    if task is not None:
        task.add_done_callback(
            lambda completed: (
                completed.exception() if not completed.cancelled() else None
            )
        )
    return metrics


async def poll_registers() -> None:
    while True:
        await asyncio.sleep(1)
        await poll_due_groups()


async def poll_due_groups(*, now: float | None = None) -> None:
    current = time.monotonic() if now is None else now
    due: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    for entry in list(registry.entries.values()):
        config = DeviceConfig.model_validate(entry["config"])
        if "poll_schedule" not in entry:
            initialize_poll_schedule(entry, config, now=current)
        for group in entry["poll_schedule"].values():
            next_poll_at = group.get("next_poll_at")
            if next_poll_at is not None and next_poll_at <= current:
                due.append((-int(group["priority"]), entry, group))
    for _, entry, group in sorted(
        due, key=lambda item: (item[0], str(item[1]["config_id"]), item[2]["id"])
    ):
        config_id = str(entry["config_id"])
        if registry.get(config_id) is not entry or config_id in _busy_targets or config_id in _removal_holds:
            continue
        await poll_group(entry, group, now=current)


async def poll_group(
    entry: dict[str, Any], group: dict[str, Any], *, now: float | None = None
) -> dict[str, Any]:
    config = DeviceConfig.model_validate(entry["config"])
    config_id = str(entry["config_id"])
    current = time.monotonic() if now is None else now
    try:
        if config.transport in {"rtu_sidecar", "ascii_sidecar"}:
            client = sidecar_clients.get(config_id)
            if client is None:
                raise ValueError("sidecar_not_configured")
            point_ids = list(group["point_ids"])
            if point_ids and len(point_ids) != len(config.points):
                for index, point_id in enumerate(point_ids):
                    if index and config.inter_message_delay_ms:
                        await asyncio.sleep(config.inter_message_delay_ms / 1000)
                    await client.refresh(config_id, point_id)
            else:
                await client.refresh(config_id)
            state = await sync_sidecar_entry(
                entry,
                client,
                polled_point_ids=set(point_ids) if point_ids else None,
            )
        elif config.points:
            client = tcp_clients.get(config_id)
            if client is None:
                raise ValueError("tcp_profile_not_configured")
            selected_ids = set(group["point_ids"])
            selected = [point for point in config.points if point.id in selected_ids]
            state = await sync_tcp_entry(entry, client, points=selected)
        else:
            state = await refresh_entry(entry)
    except (SidecarError, TimeoutError, OSError, ValueError) as exc:
        if registry.get(config_id) is not entry:
            return {"connected": False, "poll_outcome": "failed"}
        logger.warning(
            "modbus_poll_group_failed config_id=%s group_id=%s error=%s",
            config_id,
            group["id"],
            type(exc).__name__,
        )
        models = point_models.get(config_id, [])
        selected_ids = set(group["point_ids"])
        for model in models:
            if not selected_ids or model["point_id"] in selected_ids:
                model["state"]["quality"] = (
                    "stale"
                    if model["state"].get("point_value") is not None
                    else "unavailable"
                )
                model["state"]["error_code"] = type(exc).__name__
        quality_counts = _quality_counts(models)
        state = {
            "connected": quality_counts["good"] > 0,
            "transport": config.transport,
            "last_error_code": type(exc).__name__,
        }
        _record_poll_result(
            entry,
            state,
            request_success_count=0,
            request_failure_count=max(1, len(selected_ids)),
            duration_ms=0,
            quality_counts=quality_counts,
        )
        registry.update_state(config_id, state, device_id=entry["device_id"])
    failed = state.get("poll_outcome") == "failed"
    group["consecutive_failures"] = (
        int(group.get("consecutive_failures", 0)) + 1 if failed else 0
    )
    base = max(1, int(group["interval_seconds"]))
    delay = min(
        config.poll_backoff_max_seconds,
        base * (2 ** int(group["consecutive_failures"])),
    )
    group["next_poll_at"] = current + _jittered_delay(config, delay)
    return state


async def remove_config(config_id: str) -> bool:
    with _exclusive_target(config_id):
        try:
            return await _remove_config(config_id)
        except (OSError, sqlite3.Error, removal_journal.RemovalHeld, SidecarError):
            _removal_holds.add(config_id)
            logger.warning("modbus_removal_held config_id=%s", config_id)
            raise HTTPException(503, detail={
                "error": "modbus_sidecar_removal_pending", "config_id": config_id, "retryable": True,
            }) from None


async def _remove_config(config_id: str) -> bool:
    entry = registry.get(config_id)
    # A cold registry is not proof of absence. Only never-journaled local
    # clients can be closed without accessing the lifecycle store.
    tracked = entry is None or entry.get("journaled", False)
    if tracked and entry is not None and entry["owner_key"] != removal_journal.owner_key():
        raise removal_journal.RemovalHeld()
    row = removal_journal.pending().get(config_id) if tracked else None
    fence = removal_journal.fences().get(config_id) if tracked else None
    client = sidecar_clients.get(config_id)
    if row is not None:
        client = client or sidecar_client_factory()
        removal_journal.promote(row, client, _generation_floor(config_id))
    elif fence and fence.authorized_profile:
        if fence.binding == removal_journal.LOCAL:
            removal_journal.retire_local(config_id, fence, _generation_floor(config_id))
            _removal_holds.discard(config_id)
        else:
            client = client or sidecar_client_factory()
            row = removal_journal.begin_cleanup(config_id, fence, client, _generation_floor(config_id))
    elif config_id in _removal_holds or (tracked and entry is not None):
        raise removal_journal.RemovalHeld()
    if row is not None:
        _removal_holds.add(config_id)
    _detach(config_id)
    tcp_client = tcp_clients.pop(config_id, None)
    if tcp_client is not None:
        await tcp_client.close()
    if row is not None:
        await client.deconfigure(config_id)
        removal_journal.complete(row, client, _generation_floor(config_id))
        _removal_holds.discard(config_id)
    if entry is None and (row or (fence and fence.authorized_profile)):
        entry = {"config_id": config_id, "container_id": managed_credentials()[0], "integration_id": INTEGRATION_ID}
    if entry is None:
        return False
    append_runtime_event(
        "runtime.config.removed",
        entry,
        {"host": entry.get("host"), "alias": entry.get("alias")},
    )
    return True


def _quality_counts(models: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"good": 0, "stale": 0, "unavailable": 0}
    for model in models:
        quality = str(model.get("state", {}).get("quality") or "unavailable")
        counts[quality if quality in counts else "unavailable"] += 1
    return counts


def _record_poll_result(
    entry: dict[str, Any],
    state: dict[str, Any],
    *,
    request_success_count: int,
    request_failure_count: int,
    duration_ms: float,
    quality_counts: dict[str, int],
) -> None:
    if request_success_count and request_failure_count:
        outcome = "partial"
    elif request_success_count:
        outcome = "success"
    else:
        outcome = "failed"
    metrics = entry.setdefault(
        "poll_metrics",
        {
            "poll_success_count": 0,
            "poll_partial_failure_count": 0,
            "poll_failure_count": 0,
            "consecutive_failure_count": 0,
        },
    )
    counter = {
        "success": "poll_success_count",
        "partial": "poll_partial_failure_count",
        "failed": "poll_failure_count",
    }[outcome]
    metrics[counter] = int(metrics[counter]) + 1
    metrics["consecutive_failure_count"] = (
        int(metrics["consecutive_failure_count"]) + 1
        if outcome == "failed"
        else 0
    )
    metrics.update(
        last_poll_at=datetime.now(UTC).isoformat(),
        last_poll_duration_ms=round(duration_ms, 3),
        last_poll_outcome=outcome,
    )
    stale_count = quality_counts["stale"] + quality_counts["unavailable"]
    state.update(
        **metrics,
        poll_outcome=outcome,
        stale_point_count=stale_count,
        point_quality_counts=quality_counts,
        quality=(
            "unavailable"
            if not state.get("connected")
            else "degraded"
            if outcome != "success" or stale_count
            else "good"
        ),
    )
    health = (
        "offline"
        if not state.get("connected")
        else "degraded"
        if state["quality"] == "degraded"
        else "healthy"
    )
    previous_health = entry.get("poll_health")
    previous_stale = int(entry.get("stale_point_count", 0))
    if previous_health is None:
        append_runtime_event(
            "device.online" if health != "offline" else "device.offline",
            entry,
            {"transport": state.get("transport")},
        )
        if health == "degraded":
            append_runtime_event(
                "transport.degraded", entry, {"poll_outcome": outcome}
            )
    elif health != previous_health:
        if health == "offline":
            append_runtime_event("device.offline", entry, {"poll_outcome": outcome})
        elif previous_health == "offline":
            append_runtime_event("device.online", entry, {"poll_outcome": outcome})
        if health == "degraded":
            append_runtime_event(
                "transport.degraded", entry, {"poll_outcome": outcome}
            )
        elif health == "healthy" and previous_health != "healthy":
            append_runtime_event(
                "transport.recovered", entry, {"poll_outcome": outcome}
            )
    if stale_count and not previous_stale:
        append_runtime_event(
            "points.stale", entry, {"stale_point_count": stale_count}
        )
    elif not stale_count and previous_stale:
        append_runtime_event("points.recovered", entry, {})
    entry["poll_health"] = health
    entry["stale_point_count"] = stale_count


async def sync_tcp_entry(
    entry: dict[str, Any],
    client: ModbusTCPClient,
    *,
    points: list[Any] | None = None,
) -> dict[str, Any]:
    config_id = str(entry["config_id"])
    config = DeviceConfig.model_validate(entry["config"])
    selected_points = config.points if points is None else points
    snapshot = await client.snapshot(selected_points)
    _require_current_entry(entry)
    validate_write_target()
    return _store_tcp_snapshot(entry, snapshot, points=points)


def _store_tcp_snapshot(
    entry: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    points: list[Any] | None = None,
) -> dict[str, Any]:
    config_id = str(entry["config_id"])
    config = DeviceConfig.model_validate(entry["config"])
    snapshot.update(
        profile_id=config.profile_id,
        profile_version=config.profile_version,
        profile_hash=profile_hash(
            profile_id=config.profile_id,
            profile_version=config.profile_version,
            profile_provenance=config.profile_provenance,
            points=config.points,
            semantic_bindings={
                "composites": [
                    item.model_dump(mode="json") for item in config.composites
                ],
                "coil_commands": [
                    item.model_dump(mode="json") for item in config.coil_commands
                ],
            },
        ),
    )
    if not config.writes_enabled:
        for raw_point in snapshot.get("points", []):
            if isinstance(raw_point, dict):
                raw_point["writable"] = False
    refreshed_models = normalize_snapshot(snapshot, config_id=config_id)
    if points is None or config_id not in point_models:
        models = refreshed_models
    else:
        refreshed_by_id = {
            str(model["point_id"]): model for model in refreshed_models
        }
        models = [
            refreshed_by_id.get(str(model["point_id"]), model)
            for model in point_models[config_id]
        ]
    point_models[config_id] = models
    composite_models[config_id] = normalize_composites(
        config.composites, models, config_id=config_id, writes_enabled=config.writes_enabled
    )
    quality_counts = _quality_counts(models)
    unit_health = snapshot.get("unit_health", [])
    state = {
        "connected": quality_counts["good"] > 0,
        "transport": config.transport,
        "quality": "good" if snapshot.get("connected") else "unavailable",
        "profile_id": snapshot["profile_id"],
        "profile_version": snapshot["profile_version"],
        "profile_hash": snapshot["profile_hash"],
        "responsive_unit_ids": [
            item["unit_id"]
            for item in unit_health
            if item.get("last_success_at")
            and int(item.get("consecutive_error_count") or 0) == 0
        ],
        "request_count": snapshot.get("request_count", 0),
        "unit_health": unit_health,
        "poll_duration_ms": snapshot.get("poll_duration_ms", 0),
        "retry_count": snapshot.get("retry_count", 0),
        "timeout_count": snapshot.get("timeout_count", 0),
        "transport_error_count": snapshot.get("error_count", 0),
        "reconnect_count": snapshot.get("reconnect_count", 0),
        "poll_group_count": len(configured_poll_groups(config)),
        "polling_enabled": any(
            group["interval_seconds"] > 0 for group in configured_poll_groups(config)
        ),
        "points": {model["point_id"]: model["state"] for model in models},
        "composites": {
            model["composite_id"]: model["state"]
            for model in composite_models[config_id]
        },
        "config_id": config_id,
        "last_error_code": snapshot.get("last_error_code"),
    }
    _record_poll_result(
        entry,
        state,
        request_success_count=int(snapshot.get("request_success_count") or 0),
        request_failure_count=int(snapshot.get("request_failure_count") or 0),
        duration_ms=float(snapshot.get("poll_duration_ms") or 0),
        quality_counts=quality_counts,
    )
    registry.update_state(config_id, state, device_id=entry["device_id"])
    return state


async def sync_sidecar_entry(
    entry: dict[str, Any],
    client: ModbusSidecarClient,
    *,
    polled_point_ids: set[str] | None = None,
    snapshot: dict[str, Any] | None = None,
) -> dict[str, Any]:
    config_id = str(entry["config_id"])
    if snapshot is None:
        snapshot = await client.snapshot(config_id)
    _require_current_entry(entry)
    validate_write_target()
    config = DeviceConfig.model_validate(entry["config"])
    if not config.writes_enabled:
        for raw_point in snapshot.get("points", []):
            if isinstance(raw_point, dict):
                raw_point["writable"] = False
    models = normalize_snapshot(snapshot, config_id=config_id)
    point_models[config_id] = models
    composite_models[config_id] = normalize_composites(
        config.composites, models, config_id=config_id, writes_enabled=config.writes_enabled
    )
    quality_counts = _quality_counts(models)
    polled_models = (
        models
        if polled_point_ids is None
        else [model for model in models if model["point_id"] in polled_point_ids]
    )
    polled_quality_counts = _quality_counts(polled_models)
    state = {
        "connected": bool(snapshot.get("connected")),
        "transport": config.transport,
        "quality": "good" if snapshot.get("connected") else "unavailable",
        "profile_id": snapshot.get("profile_id"),
        "profile_version": snapshot.get("profile_version"),
        "profile_hash": profile_hash(
            profile_id=config.profile_id,
            profile_version=config.profile_version,
            profile_provenance=config.profile_provenance,
            points=config.points,
            semantic_bindings={
                "composites": [
                    item.model_dump(mode="json") for item in config.composites
                ],
                "coil_commands": [
                    item.model_dump(mode="json") for item in config.coil_commands
                ],
            },
        ),
        "transport_profile_hash": snapshot.get("profile_hash"),
        "port_open": snapshot.get("port_open"),
        "responsive_unit_ids": snapshot.get("responsive_unit_ids", []),
        "queue_depth": snapshot.get("queue_depth"),
        "queue_capacity": snapshot.get("queue_capacity"),
        "queue_high_water_mark": snapshot.get("queue_high_water_mark"),
        "unit_health": snapshot.get("unit_health", []),
        "reconnect_count": snapshot.get("reconnect_count", 0),
        "timeout_count": snapshot.get("timeout_count", 0),
        "crc_error_count": snapshot.get("crc_error_count", 0),
        "lrc_error_count": snapshot.get("lrc_error_count", 0),
        "transport_error_count": snapshot.get("transport_error_count", 0),
        "poll_group_count": len(configured_poll_groups(config)),
        "polling_enabled": any(
            group["interval_seconds"] > 0 for group in configured_poll_groups(config)
        ),
        "points": {model["point_id"]: model["state"] for model in models},
        "composites": {
            model["composite_id"]: model["state"]
            for model in composite_models[config_id]
        },
        "config_id": config_id,
        "last_error_code": snapshot.get("last_error_code"),
    }
    _record_poll_result(
        entry,
        state,
        request_success_count=polled_quality_counts["good"],
        request_failure_count=(
            polled_quality_counts["stale"] + polled_quality_counts["unavailable"]
        ),
        duration_ms=float(snapshot.get("poll_duration_ms") or 0),
        quality_counts=quality_counts,
    )
    registry.update_state(config_id, state, device_id=entry["device_id"])
    return state


def sidecar_config_payload(config: DeviceConfig) -> dict[str, Any]:
    payload = config.model_dump(
        exclude={
            "api_key",
            "base_url",
            "services",
            "service_bindings",
            "composites",
            "coil_commands",
            "poll_groups",
            "poll_interval_seconds",
            "inter_message_delay_ms",
            "poll_jitter_percent",
            "poll_backoff_max_seconds",
        }
    )
    payload["registers"] = payload.pop("points")
    payload["host"] = "modbus-rtu-sidecar"
    payload["serial_mode"] = "ascii" if config.transport == "ascii_sidecar" else "rtu"
    payload.pop("transport", None)
    payload.pop("tls_ca_certificate", None)
    payload.pop("tls_server_name", None)
    if config.profile_sha256 and config.profile_signature:
        transport_document = {
            "id": config.profile_id,
            "version": config.profile_version,
            "provenance": config.profile_provenance,
            "transport": {
                "serial_mode": payload["serial_mode"],
                "baud_rate": config.baud_rate,
                "parity": config.parity,
                "stop_bits": config.stop_bits,
                "data_bits": config.data_bits,
                "response_timeout_seconds": config.response_timeout_seconds,
            },
            "points": payload["registers"],
        }
        encoded = json.dumps(transport_document, sort_keys=True, separators=(",", ":")).encode()
        transport_digest = hashlib.sha256(encoded).hexdigest()
        payload["profile_sha256"] = transport_digest
        payload["profile_signature"] = sign_profile_digest(transport_digest)
    return payload


async def replay_sidecar_events(
    entry: dict[str, Any], client: ModbusSidecarClient
) -> None:
    config_id = str(entry["config_id"])
    position = sidecar_replay.setdefault(
        config_id, {"cursor": 0, "stream_id": "", "dropped": 0}
    )
    replay = await client.events(config_id, after=int(position["cursor"]))
    stream_id = str(replay.get("stream_id") or "")
    dropped = int(replay.get("dropped") or 0)
    restarted = bool(position["stream_id"] and stream_id != position["stream_id"])
    gap = bool(replay.get("gap")) or dropped < int(position["dropped"])
    if restarted or gap:
        snapshot = await sync_sidecar_entry(entry, client)
        position.update(
            cursor=int(snapshot.get("latest_sequence") or 0),
            stream_id=str(snapshot.get("stream_id") or stream_id),
            dropped=int(snapshot.get("dropped_event_count") or 0),
        )
        append_runtime_event(
            "modbus.events.resynchronized",
            entry,
            {"reason": "sidecar_restart" if restarted else "replay_gap"},
        )
        return
    for event in replay.get("events", []):
        if not isinstance(event, dict):
            continue
        append_runtime_event(
            str(event.get("event_type") or "modbus.event"),
            entry,
            {
                "sequence": event.get("sequence"),
                "payload": event.get("payload") if isinstance(event.get("payload"), dict) else {},
            },
        )
    position.update(
        cursor=int(replay.get("next_cursor") or position["cursor"]),
        stream_id=stream_id or position["stream_id"],
        dropped=dropped,
    )


def all_entities() -> list[dict[str, Any]]:
    return [
        entity_response(model)
        for config_id in sorted(set(point_models) | set(composite_models))
        for model in [
            *point_models.get(config_id, []),
            *composite_models.get(config_id, []),
        ]
    ]


def polling_diagnostics() -> dict[str, Any]:
    now = time.monotonic()
    diagnostics: dict[str, Any] = {}
    for config_id in registry.ids():
        entry = registry.get(config_id)
        if entry is None:
            continue
        config = DeviceConfig.model_validate(entry["config"])
        schedule = entry.get("poll_schedule", {})
        diagnostics[config_id] = {
            "unresolved_pulse": pulse_journal.has_pending(config_id),
            "transport": config.transport,
            "profile_id": config.profile_id,
            "poll_health": entry.get("poll_health", "unknown"),
            "metrics": dict(entry.get("poll_metrics", {})),
            "stale_point_count": int(entry.get("stale_point_count", 0)),
            "groups": [
                {
                    "id": group["id"],
                    "point_count": len(group["point_ids"]),
                    "interval_seconds": group["interval_seconds"],
                    "priority": group["priority"],
                    "enabled": group["next_poll_at"] is not None,
                    "next_poll_in_seconds": (
                        None
                        if group["next_poll_at"] is None
                        else round(max(0, group["next_poll_at"] - now), 3)
                    ),
                    "consecutive_failures": group["consecutive_failures"],
                }
                for group in sorted(schedule.values(), key=lambda item: item["id"])
            ],
        }
    return redact(diagnostics)


def find_point_model(config_id: str, device_id: str) -> dict[str, Any]:
    model = next(
        (
            item
            for item in point_models.get(config_id, [])
            if item["device_id"] == device_id
        ),
        None,
    )
    if model is None:
        raise ValueError("unknown_modbus_point")
    return model


def find_composite(config_id: str, device_id: str, config: DeviceConfig):
    composite_id = device_id.removeprefix(f"{config_id}:")
    return next(
        (item for item in config.composites if item.id == composite_id),
        None,
    )


def composite_command_value(composite, command: str, args: dict[str, Any]):
    binding = composite.commands.get(command)
    if binding is None:
        raise ValueError("unsupported_composite_command")
    if binding.argument is None:
        return binding.point_id, binding.value
    if binding.argument not in args:
        raise ValueError(f"{binding.argument}_required")
    return binding.point_id, args[binding.argument]


def resolve_coil_command(config: DeviceConfig, args: dict[str, Any]):
    command_id = str(args.get("command_id") or "").strip()
    if not command_id:
        raise ValueError("command_id_required")
    command = next(
        (candidate for candidate in config.coil_commands if candidate.id == command_id),
        None,
    )
    if command is None:
        raise ValueError("unknown_coil_command")
    point_by_id = {point.id: point for point in config.points}
    return command, [point_by_id[point_id] for point_id in command.point_ids]


def _exclusive_command(execute):
    @wraps(execute)
    async def guarded(*, config_id, device_id, command, args):
        if config_id in _busy_targets and command != "refresh" and pulse_journal.has_pending(config_id):
            raise ValueError("unresolved_pulse")
        # Resolve the entry, client, bindings and write permissions only after
        # acquiring the target. Hold it through transport waits and read-back.
        with _exclusive_target(config_id):
            entry = registry.get(config_id)
            if entry is None:
                return await execute(config_id=config_id, device_id=device_id, command=command, args=args)
            config = DeviceConfig.model_validate(entry["config"])
            clients = sidecar_clients if config.transport in {"rtu_sidecar", "ascii_sidecar"} else tcp_clients
            client = clients.get(config_id)
            owner = removal_journal.owner_key()

            def validate():
                _require_current_entry(entry)
                if config_id in pending_removal_ids():
                    raise TargetConflict("modbus_removal_pending")
                if (
                    clients.get(config_id) is not client
                    or removal_journal.owner_key() != owner or entry["owner_key"] != owner
                    or (config.container_id and config.container_id != managed_credentials()[0])
                    or DeviceConfig.model_validate(entry["config"]) != config
                ):
                    raise TargetConflict("modbus_target_changed")

            validate()
            token = write_guard.set(validate)
            try:
                result = await execute(config_id=config_id, device_id=device_id, command=command, args=args)
                validate()
                return result
            finally:
                write_guard.reset(token)
    return guarded


async def _run_coils(config_id, config, binding, client, write):
    if binding.pulse_seconds is None:
        return await write(binding.values)

    async def confirmed(values):
        result = await write(values)
        if config.transport in {"rtu_sidecar", "ascii_sidecar"}:
            if (
                not isinstance(result, dict)
                or result.get("ok") is not True
                or result.get("point_ids") != binding.point_ids
                or result.get("config_id", config_id) != config_id
            ):
                raise ValueError("pulse_confirmation_mismatch")
            actual = result.get("values")
        else:
            actual = result
        if not isinstance(actual, list) or actual != values or any(type(value) is not bool for value in actual):
            raise ValueError("pulse_confirmation_mismatch")
        return result

    # The command already owns the target, including for the reset.
    entry = get_entry_or_404(config_id)
    attempt = pulse_journal.begin(config_id, config, binding, client)
    await confirmed(binding.values)
    try:
        await asyncio.sleep(binding.pulse_seconds)
    finally:
        _require_current_entry(entry)
        clients = sidecar_clients if config.transport in {"rtu_sidecar", "ascii_sidecar"} else tcp_clients
        if clients.get(config_id) is not client or config_id in pending_removal_ids():
            raise TargetConflict("pulse_target_changed")
        current = DeviceConfig.model_validate(entry["config"])
        pulse_journal.claim_reset(attempt, current, client)
        result = await confirmed(binding.reset_values)
        validate_write_target()
        pulse_journal.complete(attempt)
    return result


@_exclusive_command
async def execute_sidecar_command(
    *, config_id: str, device_id: str, command: str, args: dict[str, Any]
) -> dict[str, Any]:
    client = sidecar_clients.get(config_id)
    entry = registry.get(config_id)
    if client is None or entry is None:
        raise ValueError("sidecar_not_configured")
    config = DeviceConfig.model_validate(entry["config"])
    if command != "refresh" and not config.writes_enabled:
        raise ValueError("writes_disabled")
    if command != "refresh" and pulse_journal.has_pending(config_id):
        raise ValueError("unresolved_pulse")
    if command == "run_coil_command":
        binding, _ = resolve_coil_command(config, args)
        result = await _run_coils(
            config_id, config, binding, client,
            lambda values: client.write_coils(config_id, binding.point_ids, values),
        )
        await sync_sidecar_entry(entry, client)
        append_runtime_event(
            "modbus.coil_command.executed",
            entry,
            {
                "command_id": binding.id,
                "idempotency": binding.idempotency,
                "pulse": binding.pulse_seconds is not None,
            },
        )
        return {"ok": True, "command_id": binding.id, "result": result}
    composite = find_composite(config_id, device_id, config)
    if composite is not None:
        if command == "refresh":
            result = await client.refresh(config_id)
        else:
            point_id, value = composite_command_value(composite, command, args)
            result = await client.write(config_id, point_id, value)
        await sync_sidecar_entry(entry, client)
        return {
            "ok": True,
            "composite_id": composite.id,
            "result": result,
        }
    model = find_point_model(config_id, device_id)
    if command == "refresh":
        result = await client.refresh(config_id, str(model["point_id"]))
    elif command == "set_value":
        if "value" not in args:
            raise ValueError("value_required")
        result = await client.write(config_id, str(model["point_id"]), args["value"])
    else:
        raise ValueError("unsupported_modbus_command")
    await sync_sidecar_entry(entry, client)
    return result


@_exclusive_command
async def execute_tcp_command(
    *, config_id: str, device_id: str, command: str, args: dict[str, Any]
) -> dict[str, Any]:
    client = tcp_clients.get(config_id)
    entry = registry.get(config_id)
    if client is None or entry is None:
        raise ValueError("tcp_profile_not_configured")
    config = DeviceConfig.model_validate(entry["config"])
    if command != "refresh" and not config.writes_enabled:
        raise ValueError("writes_disabled")
    if command != "refresh" and pulse_journal.has_pending(config_id):
        raise ValueError("unresolved_pulse")
    if command == "run_coil_command":
        binding, points = resolve_coil_command(config, args)
        values = await _run_coils(
            config_id, config, binding, client, lambda requested: client.write_coils(points, requested)
        )
        await sync_tcp_entry(entry, client)
        append_runtime_event(
            "modbus.coil_command.executed",
            entry,
            {
                "command_id": binding.id,
                "idempotency": binding.idempotency,
                "pulse": binding.pulse_seconds is not None,
            },
        )
        return {"ok": True, "command_id": binding.id, "values": values}
    composite = find_composite(config_id, device_id, config)
    if composite is not None:
        if command == "refresh":
            await sync_tcp_entry(entry, client)
            return {"ok": True, "composite_id": composite.id}
        point_id, requested_value = composite_command_value(composite, command, args)
        point = next(
            (candidate for candidate in config.points if candidate.id == point_id),
            None,
        )
        if point is None:
            raise ValueError("unknown_modbus_point")
        value = await client.write_point(point, requested_value)
        await sync_tcp_entry(entry, client)
        return {
            "ok": True,
            "composite_id": composite.id,
            "point_id": point.id,
            "value": value,
        }
    model = find_point_model(config_id, device_id)
    point = next(
        (candidate for candidate in config.points if candidate.id == model["point_id"]),
        None,
    )
    if point is None:
        raise ValueError("unknown_modbus_point")
    if command == "refresh":
        await sync_tcp_entry(entry, client)
        return {"ok": True, "point_id": point.id}
    if command != "set_value":
        raise ValueError("unsupported_modbus_command")
    if "value" not in args:
        raise ValueError("value_required")
    value = await client.write_point(point, args["value"])
    await sync_tcp_entry(entry, client)
    return {"ok": True, "point_id": point.id, "value": value}


def _register_automation_actions() -> None:
    for command_name, command_definition in commands.items():

        async def handler(request, *, _command_name=command_name):
            target = getattr(request, "target", None)
            target = target if isinstance(target, dict) else {}
            device_id = str(
                request.device_id or target.get("device_id") or "demo-device"
            )
            config_id = str(request.config_id or target.get("config_id") or device_id)
            entry = registry.get(config_id)
            if entry is None:
                raise ValueError("Unknown configured register")
            config = DeviceConfig.model_validate(entry["config"])
            if config.points:
                executor = (
                    execute_sidecar_command
                    if config.transport in {"rtu_sidecar", "ascii_sidecar"}
                    else execute_tcp_command
                )
                result = await executor(
                    config_id=config_id,
                    device_id=device_id,
                    command=_command_name,
                    args=request.args,
                )
                return {
                    "command": _command_name,
                    "device_id": device_id,
                    "config_id": config_id,
                    "result": result,
                }
            metrics = await refresh_entry(entry)
            if not metrics.get("connected"):
                raise RuntimeError("Modbus register is unavailable")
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
                "holding_register_value": metrics["holding_register_value"],
            }

        automations.action(
            command_name,
            label=str(command_definition.get("description") or command_name),
        )(handler)


_register_automation_actions()
async def _refresh_all_state() -> None:
    for entry_id in registry.ids():
        entry = registry.get(entry_id)
        if entry is not None:
            await refresh_entry(entry)


starter.state.provide(_refresh_all_state, source=INTEGRATION_ID)
