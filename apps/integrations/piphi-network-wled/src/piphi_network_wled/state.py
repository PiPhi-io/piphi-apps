from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationActionResult,
    AutomationRegistry,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    schedule_event_delivery,
    schedule_telemetry_delivery,
)
from wled import Device, LightCapability, WLEDError

from . import persistence
from .contract import CAPABILITIES, COMMANDS, color_args
from .persistence import load_state, save_state
from .privacy import redact
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION
from .wled_client import SafeWLEDClient, normalize_mac

logger = logging.getLogger(__name__)
MAX_CONFIGS = 32
MAX_CATALOG_ITEMS = 512
MAX_NAME_LENGTH = 128
COMMAND_BUDGET_SECONDS = 8.0
COMMAND_TIMEOUT_SECONDS = 2.5
POSTCONDITION_ATTEMPTS = 3
COALESCE_SECONDS = 0.25
MAX_UNKEYED_MARKERS = 64

starter = create_runtime_starter(
    integration_id=INTEGRATION_ID, integration_name=INTEGRATION_NAME, version=INTEGRATION_VERSION
)
runtime = starter.runtime
registry = starter.registry
telemetry = starter.telemetry_client
events = starter.event_client
config_sync = starter.config_sync
automations = AutomationRegistry()
capabilities = CAPABILITIES
commands = COMMANDS
client_factory = SafeWLEDClient
persisted_state: dict[str, dict[str, Any]] = {}
config_lock = asyncio.Lock()

for _event_type, _label in {
    "runtime.config.applied": "WLED configuration applied",
    "runtime.config.restored": "WLED configuration restored",
    "runtime.config.removed": "WLED configuration removed",
    "wled.unavailable": "WLED became unavailable",
    "wled.recovered": "WLED recovered",
    "wled.topology_changed": "WLED segment topology changed",
}.items():
    automations.event(_event_type, label=_label)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _device_id(mac: str) -> str:
    return f"wled-{mac}"


def _segment_id(mac: str, segment_id: int) -> str:
    return f"wled-{mac}-segment-{segment_id}"


def _catalog_name(items: dict[int, Any], item_id: Any) -> str | None:
    try:
        item = items.get(int(item_id))
    except (TypeError, ValueError):
        return None
    return str(item.name)[:MAX_NAME_LENGTH] if item is not None else None


def _normalized_byte(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 255 else None


def _normalized_color(value: Any) -> tuple[list[int] | None, int | None]:
    if not isinstance(value, (list, tuple)) or len(value) not in (3, 4):
        return None, None
    channels = [_normalized_byte(item) for item in value]
    if any(item is None for item in channels):
        return None, None
    normalized = cast(list[int], channels)
    return normalized[:3], normalized[3] if len(normalized) == 4 else None


def _segment_metrics(device: Device, segment_id: int) -> dict[str, Any]:
    segment = device.state.segments[segment_id]
    rgb, white = _normalized_color(segment.color.primary if segment.color else None)
    return {
        "connected": True,
        "stale": False,
        "power": segment.on if type(segment.on) is bool else None,
        "brightness": _normalized_byte(segment.brightness),
        "rgb_color": rgb,
        "white_channel": white,
        "color_temperature": _normalized_byte(segment.cct),
        "effect": _catalog_name(device.effects, segment.effect_id),
        "palette": _catalog_name(device.palettes, segment.palette_id),
        "effect_speed": int(segment.speed) if isinstance(segment.speed, int) else None,
        "effect_intensity": int(segment.intensity) if isinstance(segment.intensity, int) else None,
    }


def _master_metrics(device: Device) -> dict[str, Any]:
    return {
        "connected": True,
        "stale": False,
        "power": device.state.on if type(device.state.on) is bool else None,
        "brightness": _normalized_byte(device.state.brightness),
        "preset": _catalog_name(device.presets, device.state.preset_id),
    }


def _effect_metadata(device: Device, segment_id: int) -> Any:
    segment = device.state.segments[segment_id]
    try:
        effect = device.effects.get(int(segment.effect_id))
    except (TypeError, ValueError):
        return None
    return effect.metadata if effect is not None else None


def _segment_capabilities(device: Device, segment_id: int) -> tuple[list[str], list[str]]:
    segment = device.state.segments[segment_id]
    light = segment.light_capabilities or LightCapability.NONE
    values = ["connected", "stale", "power", "brightness", "effect"]
    actions = ["refresh", "set_power", "set_brightness"]
    if device.effects:
        actions.append("set_effect")
    if LightCapability.RGB_COLOR in light:
        values.append("rgb_color")
        actions.append("set_color")
    if LightCapability.WHITE_CHANNEL in light:
        values.append("white_channel")
        if "set_color" not in actions:
            actions.append("set_color")
    if LightCapability.COLOR_TEMPERATURE in light:
        values.append("color_temperature")
        if "set_color" not in actions:
            actions.append("set_color")
    metadata = _effect_metadata(device, segment_id)
    if metadata is not None:
        if metadata.palette and device.palettes:
            values.append("palette")
            actions.append("set_palette")
        if "speed" in metadata.sliders:
            values.append("effect_speed")
            actions.append("set_effect_speed")
        if "intensity" in metadata.sliders:
            values.append("effect_intensity")
            actions.append("set_effect_intensity")
    return values + actions, actions


def _available_commands(actions: list[str], caps: list[str], schemas: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": name,
            "label": COMMANDS[name]["description"],
            "kind": "action",
            "args_schema": color_args(caps) if name == "set_color" else schemas[name],
        }
        for name in actions
    ]


def entities_for_entry(entry: dict[str, Any]) -> list[dict[str, Any]]:
    device: Device | None = entry.get("device")
    if device is None:
        return []
    mac = str(entry["mac"])
    common = {"config_id": entry["config_id"], "device_id": entry["device_id"]}
    available = entry.get("status") == "available" and not entry.get("identity_mismatch")
    schemas = {name: item["args_schema"] for name, item in COMMANDS.items()}
    for name, field, catalog in (
        ("set_effect", "effect", device.effects),
        ("set_palette", "palette", device.palettes),
        ("activate_preset", "preset", device.presets),
    ):
        options = [{"value": key, "label": item.name[:MAX_NAME_LENGTH]} for key, item in catalog.items()]
        schemas[name] = {field: {**schemas[name][field], "options": options}}
    master_actions = ["refresh", "set_power", "set_brightness"]
    master_caps = ["connected", "stale", "power", "brightness", *master_actions]
    if device.presets:
        master_caps += ["preset", "activate_preset"]
        master_actions.append("activate_preset")
    if not available:
        master_actions = ["refresh"]
        master_caps = [cap for cap in master_caps if cap not in COMMANDS or cap == "refresh"]
    entities = [
        {
            "id": entry["device_id"],
            "name": entry.get("alias") or device.info.name,
            "entity_type": "light",
            **common,
            "capabilities": master_caps,
            "available_commands": _available_commands(master_actions, master_caps, schemas),
            "attributes": {"scope": "master", "firmware_version": str(device.info.version or "unknown")},
        }
    ]
    for segment_id in sorted(device.state.segments):
        segment = device.state.segments[segment_id]
        caps, actions = _segment_capabilities(device, segment_id)
        if not available:
            actions = ["refresh"]
            caps = [cap for cap in caps if cap not in COMMANDS or cap == "refresh"]
        entities.append(
            {
                "id": _segment_id(mac, segment_id),
                "name": segment.name or f"Segment {segment_id}",
                "entity_type": "light",
                **common,
                "capabilities": caps,
                "available_commands": _available_commands(actions, caps, schemas),
                "attributes": {
                    "scope": "segment",
                    "segment_id": segment_id,
                    "start": segment.start,
                    "stop": segment.stop,
                },
            }
        )
    return entities


def append_runtime_event(
    event_type: str, entry: dict[str, Any], payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    clean = redact(payload or {})
    event = build_local_event_record(
        event_type=event_type, device=entry, payload=clean, source=INTEGRATION_ID, severity="info"
    )
    registry.append_event(event)
    task = schedule_event_delivery(
        process_state=runtime.process_state,
        event_client=events,
        auth_context=runtime.auth,
        event_type=event_type,
        device=entry,
        payload=clean,
        source=INTEGRATION_ID,
        severity="info",
    )
    task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)
    return event


def _deliver(entry: dict[str, Any], metrics: dict[str, Any]) -> None:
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
        task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)


def _publish(
    entry: dict[str, Any], device: Device, *, observed_at: float, source: str, stage_only: bool = False
) -> bool:
    if observed_at <= float(entry.get("observed_at", 0)):
        return False
    mac = normalize_mac(device.info.mac_address)
    if mac != entry["mac"]:
        entry["identity_mismatch"] = True
        raise ValueError("WLED hardware identity changed at the configured host")
    if source == "websocket" and entry.get("status") == "unavailable":
        return False
    entry.pop("identity_mismatch", None)
    previous_segments = set(entry.get("segment_ids", []))
    segment_ids = set(device.state.segments)
    entry.update(
        {
            "device": device,
            "observed_at": observed_at,
            "last_success_at": _now(),
            "status": "available",
            "consecutive_failures": 0,
            "segment_ids": sorted(segment_ids),
            "source": source,
        }
    )
    state = {
        "master": _master_metrics(device),
        "segments": {str(item): _segment_metrics(device, item) for item in sorted(segment_ids)},
        "observed_at": entry["last_success_at"],
        "source": source,
    }
    entry["last_good"] = deepcopy(state)
    if not stage_only:
        _publish_state(entry, state, previous_segments)
    return True


def _publish_state(entry: dict[str, Any], state: dict[str, Any], previous_segments: set[int]) -> None:
    segment_ids = set(entry["segment_ids"])
    registry.update_state(str(entry["config_id"]), state, device_id=str(entry["device_id"]))
    _deliver(entry, state)
    if previous_segments and previous_segments != segment_ids:
        append_runtime_event(
            "wled.topology_changed",
            entry,
            {
                "added": sorted(segment_ids - previous_segments),
                "removed": sorted(previous_segments - segment_ids),
            },
        )


def _cache_owner(config: dict[str, Any]) -> dict[str, str | None]:
    return {
        "container_id": os.getenv("PIPHI_CONTAINER_ID", "").strip() or config.get("container_id"),
        "integration_id": os.getenv("PIPHI_INTEGRATION_ID") or config.get("integration_id"),
    }


def _owned_records(records: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {
        key: record for key, record in records.items()
        if isinstance(record.get("owner"), dict) and record["owner"] == _cache_owner(record["owner"])
    }


async def _persist(*, removed: str | None = None, candidate: dict[str, Any] | None = None) -> None:
    # Keep inactive reservations even after a transient restore failure.
    disk = await persistence.transaction(load_state)
    records = _owned_records(disk)
    if removed is not None:
        records.pop(removed, None)
    entries = dict(registry.entries)
    if candidate is not None:
        if candidate["cache_owner"] != _cache_owner(candidate["config"]):
            raise ValueError("WLED configuration owner changed during apply")
        entries[candidate["config_id"]] = candidate
    records.update({
        str(key): {
            "owner": value["cache_owner"],
            "mac": value.get("mac"),
            "device_id": value.get("device_id"),
            "last_good": value.get("last_good"),
            "segment_ids": value.get("segment_ids", []),
        }
        for key, value in entries.items()
        if value.get("cache_owner") == _cache_owner(value.get("config", {}))
    })
    staged = deepcopy(records)
    try:
        records = await persistence.transaction(save_state, staged)
    except (asyncio.CancelledError, OSError, ValueError, TypeError):
        if candidate is not None:
            key = candidate["config_id"]
            try:
                await persistence.transaction(persistence.rollback_candidate, key, disk.get(key), staged[key])
            except (OSError, ValueError, TypeError):
                logger.error("WLED configuration rollback requires storage repair")
        raise
    persisted_state.clear()
    persisted_state.update(deepcopy(records))


async def retain_cached_state(configs: dict[str, dict[str, Any]]) -> None:
    """Prune inactive records without promoting any of them to live configurations."""
    async with config_lock:
        retained = {
            key: record for key, record in persisted_state.items()
            if registry.get(key) is not None
            or (key in configs and record.get("owner") == _cache_owner(configs[key]))
        }
        if len(retained) != len(persisted_state):
            retained = await persistence.transaction(save_state, deepcopy(retained))
            persisted_state.clear()
            persisted_state.update(retained)


async def restore_runtime_state() -> None:
    async with config_lock:
        try:
            records = await persistence.transaction(load_state)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            logger.exception("wled_state_restore_failed")
            records = {}
        else:
            try:
                await persistence.transaction(persistence.probe_storage)
            except persistence.StorageUnavailable:
                logger.warning("WLED storage unavailable at startup")
        persisted_state.clear()
        persisted_state.update(_owned_records(records))


def _mark_unavailable(entry: dict[str, Any]) -> dict[str, Any]:
    failures = int(entry.get("consecutive_failures", 0)) + 1
    first = entry.get("status") != "unavailable"
    entry["status"] = "unavailable"
    entry.pop("last_command", None)
    entry["consecutive_failures"] = failures
    state = deepcopy(entry.get("last_good") or {"master": {}, "segments": {}})
    state.update(
        {"connected": False, "stale": bool(entry.get("last_good")), "consecutive_failures": failures}
    )
    registry.update_state(str(entry["config_id"]), state, device_id=str(entry["device_id"]))
    if first:
        reason = "identity_mismatch" if entry.get("identity_mismatch") else "device_unreachable"
        append_runtime_event("wled.unavailable", entry, {"reason": reason})
    return state


async def refresh_entry(entry: dict[str, Any], *, source: str = "poll") -> dict[str, Any]:
    async with entry["refresh_lock"]:
        if entry.get("retired"):
            raise RuntimeError("WLED configuration changed before refresh")
        try:
            device = await entry["client"].update()
            was_unavailable = entry.get("status") == "unavailable"
            _publish(entry, device, observed_at=time.perf_counter(), source=source)
            _ensure_websocket_task(entry)
            if was_unavailable:
                append_runtime_event("wled.recovered", entry)
            return deepcopy(entry["last_good"])
        except (WLEDError, OSError, TimeoutError, ValueError):
            return _mark_unavailable(entry)


async def _poll_loop(entry: dict[str, Any]) -> None:
    while True:
        config = DeviceConfig.model_validate(entry["config"])
        ws_active = bool(entry.get("ws_active"))
        delay = config.reconciliation_interval_seconds if ws_active else config.poll_interval_seconds
        await asyncio.sleep(delay)
        await refresh_entry(entry, source="reconcile" if ws_active else "poll")


async def _websocket_loop(entry: dict[str, Any]) -> None:
    backoff = 1
    while True:
        device: Device | None = entry.get("device")
        if device is None or device.info.websocket is None:
            return
        try:
            async with entry["refresh_lock"]:
                await entry["client"].connect()
            entry["ws_active"] = True

            def receive(updated: Device) -> None:
                if entry["refresh_lock"].locked():
                    return
                try:
                    _publish(entry, updated, observed_at=time.perf_counter(), source="websocket")
                except ValueError:
                    entry["identity_mismatch"] = True
                    _mark_unavailable(entry)

            await entry["client"].listen(receive)
        except (WLEDError, OSError, TimeoutError, ValueError):
            entry["ws_active"] = False
        finally:
            await entry["client"].disconnect()
            entry["ws_active"] = False
        if registry.get(str(entry["config_id"])) is entry:
            await refresh_entry(entry, source="websocket_reconcile")
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60)


def _ensure_websocket_task(entry: dict[str, Any]) -> None:
    device: Device | None = entry.get("device")
    current = entry.get("ws_task")
    if (
        device is not None
        and device.info.websocket is not None
        and (not isinstance(current, asyncio.Task) or current.done())
    ):
        entry["ws_task"] = asyncio.create_task(_websocket_loop(entry), name=f"wled-ws-{entry['config_id']}")


def _start_tasks(entry: dict[str, Any]) -> None:
    entry["poll_task"] = asyncio.create_task(_poll_loop(entry), name=f"wled-poll-{entry['config_id']}")
    _ensure_websocket_task(entry)


async def _close_client(client: Any) -> None:
    try:
        close = getattr(client, "close", None) or client.disconnect
        await close()
    except Exception as exc:  # noqa: BLE001 - cleanup must not mask the original error
        logger.warning("WLED client cleanup failed: %s", type(exc).__name__)


async def _stop_tasks(entry: dict[str, Any]) -> None:
    tasks = [entry.get("poll_task"), entry.get("ws_task")]
    for task in tasks:
        if isinstance(task, asyncio.Task):
            task.cancel()
    await _close_client(entry["client"])
    await asyncio.gather(*(task for task in tasks if isinstance(task, asyncio.Task)), return_exceptions=True)


async def apply_config(
    config: DeviceConfig, *, restored: bool = False, allow_unavailable: bool = False
) -> None:
    async with config_lock, AsyncExitStack() as candidate_cleanup:
        # Do not replace an existing client or reset an unreadable ledger.
        disk = await persistence.transaction(load_state)
        config_id = str(config.config_id or config.id)
        existing = registry.get(config_id)
        if existing is None and len(registry.ids()) >= MAX_CONFIGS:
            raise ValueError("WLED configuration limit reached")
        await persistence.transaction(persistence.probe_storage)
        candidate_client = client_factory(config.host)
        candidate_cleanup.push_async_callback(_close_client, candidate_client)
        owner = _cache_owner(config.model_dump())
        if existing and existing.get("cache_owner") != owner:
            raise ValueError("WLED configuration owner changed")
        stored = disk.get(config_id, persisted_state.get(config_id, {}))
        if stored.get("owner", owner) != owner:
            stored = {}
        expected_mac = str(existing.get("mac") if existing else stored.get("mac") or "")
        try:
            device = await candidate_client.update()
            mac = normalize_mac(device.info.mac_address)
            if expected_mac and mac != expected_mac:
                raise ValueError("WLED hardware identity does not match the configured device")
        except ValueError:
            if existing is not None and existing["host"] == config.host:
                existing["identity_mismatch"] = True
                _mark_unavailable(existing)
            raise
        except (WLEDError, OSError, TimeoutError):
            if existing is not None and existing["host"] == config.host:
                _mark_unavailable(existing)
            if not allow_unavailable or not expected_mac:
                raise ConnectionError("WLED device is unavailable") from None
            # Keep the authorized config, not a failed HTTP session. The
            # adapter creates a new vendor client lazily on the next poll.
            await candidate_cleanup.aclose()
            device = None
            mac = expected_mac
        identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
        entry: dict[str, Any] = {
            **identity,
            "config_id": config_id,
            "cache_owner": owner,
            "device_id": _device_id(mac),
            "mac": mac,
            "host": config.host,
            "alias": config.alias,
            "config": redact(config.model_dump()),
            "client": candidate_client,
            "device": device,
            "refresh_lock": asyncio.Lock(),
            "command_lock": asyncio.Lock(),
            "status": "initializing",
            "segment_ids": [],
        }
        if stored:
            entry.update(
                {key: deepcopy(stored[key]) for key in ("last_good", "segment_ids") if key in stored}
            )
            entry["write_receipts"] = {
                key: (signature, outcome) for key, signature, outcome in stored.get("receipts", [])
            }
        previous_segments = set(entry["segment_ids"])
        if device is not None:
            _publish(entry, device, observed_at=time.perf_counter(), source="config", stage_only=True)
        else:
            entry["status"] = "unavailable"
        async with AsyncExitStack() as locks:
            if existing is not None:
                await locks.enter_async_context(existing["command_lock"])
                await locks.enter_async_context(existing["refresh_lock"])
                entry["write_receipts"] = existing.get("write_receipts", {})
                entry["unkeyed_markers"] = existing.get("unkeyed_markers", {}).copy()
            # Until the snapshot commits the candidate is private and disposable.
            await _persist(candidate=entry)
            entry["storage_ready"] = True
            if existing is not None:
                existing["retired"] = True
            registry.set(config_id, entry)
            candidate_cleanup.pop_all()
            _start_tasks(entry)
            try:
                snapshot = deepcopy(entry.get("last_good") or {})
                if device is not None:
                    _publish_state(entry, snapshot, previous_segments)
                else:
                    registry.update_state(config_id, snapshot, device_id=entry["device_id"])
                append_runtime_event("runtime.config.restored" if restored else "runtime.config.applied", entry)
            finally:
                if existing is not None:
                    await asyncio.shield(_stop_tasks(existing))


async def remove_config(config_id: str) -> bool:
    async with config_lock:
        entry = registry.get(config_id)
        if entry is None:
            if config_id not in persisted_state:
                return False
            await _persist(removed=config_id)
            return True
        async with entry["command_lock"]:
            if registry.get(config_id) is not entry:
                return False
            entry["retired"] = True
            registry.remove(config_id)
            await _stop_tasks(entry)
        await _persist(removed=config_id)
        append_runtime_event("runtime.config.removed", entry)
        return True


def get_entry_or_404(config_id: str) -> dict[str, Any]:
    entry = registry.get(config_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="unknown WLED configuration")
    return entry


def _bounded_byte(value: Any, name: str) -> int:
    if type(value) is not int or not 0 <= value <= 255:
        raise ValueError(f"{name} must be an integer from 0 to 255")
    return value


def _resolve_catalog(items: dict[int, Any], value: Any, name: str) -> int:
    if type(value) is int and value in items:
        return value
    if isinstance(value, str):
        matches = [key for key, item in items.items() if item.name.casefold() == value.casefold()]
        if len(matches) == 1:
            return matches[0]
    raise ValueError(f"Unknown {name}; select an item advertised by this device")


class UnknownWrite(RuntimeError):
    """The device may have applied the write. Never retry it."""


@asynccontextmanager
async def _command_window(
    entry: dict[str, Any], start: float, send_by: float, signature: str, key: str | None
) -> AsyncIterator[asyncio.Timeout]:
    markers: dict[str, float] = entry.setdefault("unkeyed_markers", {})
    try:
        async with asyncio.timeout_at(send_by) as budget, entry["command_lock"], entry["refresh_lock"]:
            try:
                yield budget
            finally:
                # Start the duplicate guard at exit, even on slow cancellation.
                if not key and markers.get(signature) == float("inf"):
                    markers[signature] = asyncio.get_running_loop().time() + COALESCE_SECONDS
    except TimeoutError as exc:
        # The original may have reserved the key while this request waited
        # behind its preflight. A queue timeout cannot then prove non-delivery.
        receipt = entry["write_receipts"].get(key) if key else None
        if (receipt and receipt[0] == signature) or (
            not key and markers.get(signature, 0) > start
        ):
            raise UnknownWrite("WLED write outcome is ambiguous") from exc
        raise


async def _command_read(entry: dict[str, Any], client: SafeWLEDClient, source: str) -> dict[str, Any]:
    """Read under refresh_lock. Polling's retained state is never command evidence."""
    previous = getattr(client, "last_observation", None)
    try:
        device = await client.update()
        raw = getattr(client, "last_observation", None)
        if not isinstance(raw, dict) or raw is previous or client is not entry["client"]:
            raise ValueError("Missing fresh WLED observation")
        info = raw.get("info")
        mac = info.get("mac") if isinstance(info, dict) else None
        if not isinstance(mac, str) or normalize_mac(mac) != entry["mac"]:
            entry["identity_mismatch"] = True
            raise ValueError("WLED hardware identity changed")
        if not isinstance(raw.get("state"), dict) or not _publish(
            entry, device, observed_at=time.perf_counter(), source=source
        ):
            raise ValueError("Missing fresh WLED state")
        return cast(dict[str, Any], raw["state"])
    except Exception:
        _mark_unavailable(entry)
        raise


def _target(raw: dict[str, Any], device: Device, segment_id: int | None) -> tuple[dict[str, Any], Any]:
    if segment_id is None:
        return raw, device.state
    segments = raw.get("seg")
    if not isinstance(segments, list) or any(
        not isinstance(item, dict) or type(item.get("id")) is not int for item in segments
    ):
        raise ValueError("Invalid WLED segment list")
    matches = [item for item in segments if item["id"] == segment_id]
    segment = device.state.segments.get(segment_id)
    if (len(matches) != 1 or segment is None or type(segment.segment_id) is not int
            or segment.segment_id != segment_id):
        raise ValueError("Missing or ambiguous WLED segment")
    return matches[0], segment


def _matches(raw: dict[str, Any], parsed: Any, fields: dict[str, Any]) -> bool:
    # The vendor model can default, coerce or retain missing values. Require both views.
    keys = {
        "on": "on", "brightness": "bri", "preset": "ps", "cct": "cct",
        "effect": "fx", "palette": "pal", "speed": "sx", "intensity": "ix",
    }
    for name, expected in fields.items():
        if name == "color_primary":
            colors = raw.get("col")
            if not isinstance(colors, list) or not colors or not isinstance(colors[0], list):
                return False
            for color in (colors[0], parsed.color.primary if parsed.color else None):
                rgb, white = _normalized_color(color)
                if rgb != list(expected[:3]) or (len(expected) == 4 and white != expected[3]):
                    return False
        else:
            attr = name + "_id" if name in {"preset", "effect", "palette"} else name
            for value in (raw.get(keys[name]), getattr(parsed, attr, None)):
                if type(value) is not type(expected) or value != expected:
                    return False
    return True


async def execute_command(
    entry: dict[str, Any], entity_id: str, command: str, params: dict[str, Any],
    *, idempotency_key: str | None = None,
) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    start = loop.time()
    # Include queueing in preflight. Reserve the last third for readback and leave
    # Core two seconds for HTTP and serialization outside this command.
    send_by = start + COMMAND_BUDGET_SECONDS / 3
    write_by = start + COMMAND_BUDGET_SECONDS * 2 / 3
    deadline = start + COMMAND_BUDGET_SECONDS
    signature = persistence.fingerprint(
        json.dumps([entity_id, command, params], sort_keys=True, separators=(",", ":"))
    )
    if idempotency_key:
        idempotency_key = persistence.fingerprint(idempotency_key)
    receipts = entry.setdefault("write_receipts", {})
    if idempotency_key and receipts.get(idempotency_key) == (signature, None):
        raise UnknownWrite("WLED write outcome is ambiguous")
    async with _command_window(entry, start, send_by, signature, idempotency_key) as budget:
        if entry.get("retired") or registry.get(str(entry["config_id"])) is not entry:
            raise RuntimeError("WLED configuration changed before the command could run")
        if entry["cache_owner"] != _cache_owner(entry["config"]):
            raise ValueError("WLED configuration owner changed")
        markers: dict[str, float] = entry["unkeyed_markers"]
        # Use arrival time: a duplicate queued during the guard must not outwait it.
        for prior, expiry in list(markers.items()):
            if expiry <= start:
                del markers[prior]
        if not idempotency_key and signature in markers:
            raise UnknownWrite("WLED write outcome is ambiguous")
        client: SafeWLEDClient = entry["client"]
        receipt = None
        scope = (str(entry["config_id"]), entry["cache_owner"], entry["mac"])
        if command != "refresh" or idempotency_key:
            if not entry.get("storage_ready"):
                raise UnknownWrite("WLED write history unavailable")
            try:
                disk = await persistence.transaction(persistence.read_receipts, *scope)
                if not idempotency_key:
                    await persistence.transaction(persistence.probe_storage)
            except Exception as exc:
                raise UnknownWrite("WLED write history unavailable") from exc
            receipts.clear()
            receipts.update(disk)
        if idempotency_key and idempotency_key in receipts:
            prior_signature, receipt = receipts[idempotency_key]
            if prior_signature != signature:
                raise ValueError("Conflicting WLED command key")
            if receipt is None:
                raise UnknownWrite("WLED write outcome is ambiguous")
        if command != "refresh" and (entry.get("status") != "available" or entry.get("identity_mismatch")):
            raise ValueError("WLED device is unavailable")
        raw = await _command_read(entry, client, "command" if command == "refresh" else "before_write")
        device: Device | None = entry.get("device")
        if device is None:
            raise RuntimeError("WLED state is unavailable")
        catalog_field = {
            "set_effect": "effect", "set_palette": "palette", "activate_preset": "preset"
        }.get(command)
        named = catalog_field if catalog_field and isinstance(params.get(catalog_field), str) else None
        if receipt is not None and named:
            # Legacy completions do not attest which numeric ID the name meant.
            catalog = getattr(device, named + "s")
            try:
                current_id = _resolve_catalog(catalog, params[named], named)
            except ValueError as exc:
                raise UnknownWrite("WLED catalog target is ambiguous") from exc
            if not isinstance(receipt, dict) or receipt["resolved_id"] != current_id:
                raise UnknownWrite("WLED catalog target is ambiguous")
            receipt = receipt["recovered"]
        elif isinstance(receipt, dict):
            raise UnknownWrite("WLED catalog target is ambiguous")
        advertised = next((item for item in entities_for_entry(entry) if item["id"] == entity_id), None)
        if advertised is None or command not in {item["id"] for item in advertised["available_commands"]}:
            raise ValueError("Command is not available for this WLED entity")
        if command == "set_color":
            channels_by_name = (
                ("red", "green", "blue", "white") if "white" in params else ("red", "green", "blue")
            )
            if params.keys() == set(channels_by_name):
                params = {"rgbw" if "white" in params else "rgb": [params[key] for key in channels_by_name]}
            if set(params) - {"rgb", "rgbw", "cct"}:
                raise ValueError("Provide all RGB channels with optional white, or cct alone")
        elif params.keys() - COMMANDS[command]["args_schema"].keys():
            raise ValueError("Unexpected WLED command argument")
        segment_id = advertised.get("attributes", {}).get("segment_id")
        target, parsed = _target(raw, device, segment_id)
        response: dict[str, Any] = {
            "command": command, "entity_id": entity_id, "device_id": entry["device_id"],
            "config_id": entry["config_id"],
        }
        if command == "refresh":
            return {
                **response, "state": deepcopy(entry["last_good"]), "outcome": "success", "operation": "read",
            }
        else:
            fields: dict[str, Any]
            if command == "set_power":
                on = params.get("on")
                if type(on) is not bool:
                    raise ValueError("on must be a boolean")
                fields = {"on": on}
            elif command == "set_brightness":
                brightness = _bounded_byte(params.get("brightness"), "brightness")
                fields = {"brightness": brightness, "on": True}
            elif command == "set_color":
                if len(params) != 1:
                    raise ValueError("Provide exactly one of rgb, rgbw or cct")
                if segment_id is None:
                    raise ValueError("Color targets a segment")
                segment = device.state.segments[segment_id]
                light = segment.light_capabilities or LightCapability.NONE
                if "cct" in params:
                    if LightCapability.COLOR_TEMPERATURE not in light:
                        raise ValueError("Segment does not support color temperature")
                    cct = _bounded_byte(params["cct"], "cct")
                    fields = {"cct": cct, "on": True}
                else:
                    color = params.get("rgbw", params.get("rgb"))
                    if not isinstance(color, list) or len(color) != (4 if "rgbw" in params else 3):
                        raise ValueError("rgb or rgbw must contain three or four channels")
                    channels = tuple(_bounded_byte(item, "color channel") for item in color)
                    if len(channels) == 3 and LightCapability.RGB_COLOR not in light:
                        raise ValueError("Segment does not support RGB")
                    if len(channels) == 4 and LightCapability.WHITE_CHANNEL not in light:
                        raise ValueError("Segment does not support RGBW")
                    fields = {"color_primary": channels, "on": True}
            elif command == "set_effect":
                effect = _resolve_catalog(device.effects, params.get("effect"), "effect")
                fields = {"effect": effect, "on": True}
            elif command == "set_palette":
                palette = _resolve_catalog(device.palettes, params.get("palette"), "palette")
                fields = {"palette": palette}
            elif command == "set_effect_speed":
                speed = _bounded_byte(params.get("speed"), "speed")
                fields = {"speed": speed}
            elif command == "set_effect_intensity":
                intensity = _bounded_byte(params.get("intensity"), "intensity")
                fields = {"intensity": intensity}
            elif command == "activate_preset":
                preset = _resolve_catalog(device.presets, params.get("preset"), "preset")
                fields = {"preset": preset}
            else:
                raise ValueError("Unsupported WLED command")
        if "on" in fields and (type(target.get("on")) is not bool or target["on"] is not parsed.on):
            raise ValueError("Missing or contradictory WLED power state")
        previous = entry.get("last_command")
        if receipt is not None:
            if not _matches(target, parsed, fields):
                raise ValueError("Fresh WLED state contradicts prior receipt")
            return {
                **response, "state": deepcopy(entry["last_good"]), "outcome": "confirmed",
                "device_confirmed": True, "confirmation_status": "confirmed",
                "recovered_after_ambiguous_write": receipt,
            }
        if not idempotency_key and previous and previous[0] == signature and start - previous[1] < COALESCE_SECONDS:
            if named and previous[3] != fields[named]:
                raise UnknownWrite("WLED catalog target is ambiguous")
            if not _matches(target, parsed, fields):
                raise ValueError("Fresh WLED state contradicts recent command")
            return cast(dict[str, Any], deepcopy(previous[2]))
        if loop.time() >= send_by or budget.expired():
            raise TimeoutError("WLED preflight expired")
        if idempotency_key:
            # Reserve before the first possible send, including caller cancellation.
            expected = receipts.copy()
            if len(receipts) >= persistence.MAX_RECEIPTS:
                oldest = next((key for key, (_, result) in receipts.items() if result is not None), None)
                if oldest is None:
                    raise ValueError("Too many unresolved WLED writes")
                del receipts[oldest]
            receipts[idempotency_key] = (signature, None)
            try:
                await persistence.transaction(persistence.update_receipts, *scope, expected, receipts.copy())
            except Exception as exc:
                raise UnknownWrite("WLED write reservation unavailable") from exc
            if (loop.time() >= send_by or budget.expired() or entry.get("retired")
                    or registry.get(scope[0]) is not entry or _cache_owner(entry["config"]) != scope[1]):
                raise UnknownWrite("WLED write reservation expired")
        else:
            if len(markers) >= MAX_UNKEYED_MARKERS:
                raise ValueError("Too many unresolved WLED writes")
            markers[signature] = float("inf")  # Reserved until confirmation or command exit.
        budget.reschedule(None)
        entry.pop("last_command", None)
        recovered = False
        try:
            async with asyncio.timeout_at(min(write_by, loop.time() + COMMAND_TIMEOUT_SECONDS)) as write_timer:
                if "preset" in fields:
                    await client.preset(fields["preset"])
                elif segment_id is None:
                    await client.master(**fields)
                else:
                    await client.segment(segment_id, **fields)
            recovered = write_timer.expired()
        except Exception:  # noqa: BLE001 - any exception after dispatch may follow a device effect
            recovered = True
        source = "ambiguous_write_reconcile" if recovered else "read_after_write"
        for _ in range(POSTCONDITION_ATTEMPTS):
            if loop.time() >= deadline:
                break
            read_timer = asyncio.timeout_at(deadline)
            try:
                async with read_timer:
                    raw = await _command_read(entry, client, source)
                    if read_timer.expired() or loop.time() >= deadline:
                        break
                    target, parsed = _target(raw, entry["device"], segment_id)
                    if not _matches(target, parsed, fields):
                        continue
                    response.update(
                        state=deepcopy(entry["last_good"]), outcome="confirmed", device_confirmed=True,
                        confirmation_status="confirmed", recovered_after_ambiguous_write=recovered,
                    )
                    if idempotency_key:
                        outcome = {"resolved_id": fields[named], "recovered": recovered} if named else recovered
                        completed = {**receipts, idempotency_key: (signature, outcome)}
                        try:
                            await persistence.transaction(
                                persistence.update_receipts, *scope, receipts.copy(), completed
                            )
                        except Exception as exc:
                            raise UnknownWrite("WLED confirmation storage unavailable") from exc
                        receipts[idempotency_key] = (signature, outcome)
                    else:
                        del markers[signature]
                    entry["last_command"] = (
                        signature, loop.time(), deepcopy(response), fields[named] if named else None
                    )
                    return response
            except UnknownWrite:
                raise
            except Exception:  # noqa: BLE001 - a failed read cannot prove rejection
                if read_timer.expired() or entry.get("identity_mismatch"):
                    break
        raise UnknownWrite("WLED command outcome is ambiguous: postcondition not observed")


def diagnostics_for(entry: dict[str, Any]) -> dict[str, Any]:
    device: Device | None = entry.get("device")
    return cast(
        dict[str, Any],
        redact(
            {
                "config_id": entry["config_id"],
                "device_id": entry["device_id"],
                "mac": entry["mac"],
                "host": entry["host"],
                "status": entry.get("status"),
                "source": entry.get("source"),
                "websocket_active": bool(entry.get("ws_active")),
                "consecutive_failures": entry.get("consecutive_failures", 0),
                "firmware": str(device.info.version) if device and device.info.version else None,
                "architecture": device.info.architecture if device else None,
                "segments": sorted(device.state.segments) if device else entry.get("segment_ids", []),
                "effects": [
                    item.name[:MAX_NAME_LENGTH] for item in list(device.effects.values())[:MAX_CATALOG_ITEMS]
                ]
                if device
                else [],
                "palettes": [
                    item.name[:MAX_NAME_LENGTH] for item in list(device.palettes.values())[:MAX_CATALOG_ITEMS]
                ]
                if device
                else [],
                "presets": [
                    item.name[:MAX_NAME_LENGTH] for item in list(device.presets.values())[:MAX_CATALOG_ITEMS]
                ]
                if device
                else [],
            }
        ),
    )


def _register_actions() -> None:
    for command_name, definition in COMMANDS.items():

        async def handler(request: Any, *, _command: str = command_name) -> AutomationActionResult:
            # Python dict/list equality treats False, 0 and 0.0 as interchangeable.
            if hasattr(request, "params") and json.dumps(request.params, sort_keys=True) != json.dumps(
                request.args, sort_keys=True
            ):
                raise ValueError("Conflicting WLED command arguments")
            target = getattr(request, "target", {})
            if not isinstance(target, dict) or "segment_id" in target:
                raise ValueError("Expected one WLED entity target")
            config_id = str(request.config_id or target.get("config_id") or "")
            entity_id = str(request.entity_id or target.get("entity_id") or "")
            if not config_id or not entity_id:
                raise ValueError("A configured WLED entity target is required")
            entry = get_entry_or_404(config_id)
            for key, owner in entry["cache_owner"].items():
                if any(value is not None and value != owner for value in (getattr(request, key), target.get(key))):
                    raise ValueError("WLED command owner does not match the configuration")
            if request.device_id != entry["device_id"] or any(
                key in target and target[key] != value
                for key, value in (("config_id", config_id), ("entity_id", entity_id),
                                   ("device_id", request.device_id))
            ):
                raise ValueError("WLED device does not match the configuration")
            try:
                result = await execute_command(
                    entry, entity_id, _command, dict(request.args),
                    idempotency_key=request.idempotency_key or request.command_id,
                )
            except UnknownWrite as exc:
                return AutomationActionResult.failure(
                    str(exc),
                    metadata={
                        "command": _command, "config_id": config_id, "device_id": request.device_id,
                        "entity_id": entity_id, "outcome": "unknown", "device_confirmed": False,
                        "effect_state": "unknown", "delivery_status": "ambiguous",
                        "confirmation_status": "unknown",
                    },
                )
            except Exception:  # noqa: BLE001 - avoid exposing adapter details through the SDK
                return AutomationActionResult.failure("WLED command rejected before dispatch")
            return AutomationActionResult.success(result)

        automations.action(command_name, label=str(definition["description"]))(handler)


_register_actions()


async def refresh_all() -> None:
    for entry in list(registry.entries.values()):
        await refresh_entry(entry)


starter.state.provide(refresh_all, source=INTEGRATION_ID)
