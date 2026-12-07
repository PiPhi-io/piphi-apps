from __future__ import annotations

import asyncio
import json
import logging
import time
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import HTTPException
from piphi_runtime_kit_python import (
    AutomationRegistry,
    build_local_event_record,
    build_runtime_identity,
    create_runtime_starter,
    schedule_event_delivery,
    schedule_telemetry_delivery,
)
from wled import Device, LightCapability, WLEDError

from .contract import CAPABILITIES, COMMANDS
from .persistence import load_state, save_state
from .privacy import redact
from .schemas import DeviceConfig
from .settings import INTEGRATION_ID, INTEGRATION_NAME, INTEGRATION_VERSION
from .wled_client import SafeWLEDClient, normalize_mac

logger = logging.getLogger(__name__)
MAX_CONFIGS = 32
MAX_CATALOG_ITEMS = 512
MAX_NAME_LENGTH = 128
COMMAND_TIMEOUT_SECONDS = 10.0
POSTCONDITION_ATTEMPTS = 3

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
        "power": bool(segment.on),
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
        "power": bool(device.state.on),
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
    actions = ["refresh", "set_power", "set_brightness", "set_effect"]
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
        if metadata.palette:
            values.append("palette")
            actions.append("set_palette")
        if "speed" in metadata.sliders:
            values.append("effect_speed")
            actions.append("set_effect_speed")
        if "intensity" in metadata.sliders:
            values.append("effect_intensity")
            actions.append("set_effect_intensity")
    return values + actions, actions


def entities_for_entry(entry: dict[str, Any]) -> list[dict[str, Any]]:
    device: Device | None = entry.get("device")
    if device is None:
        return []
    mac = str(entry["mac"])
    common = {"config_id": entry["config_id"], "device_id": entry["device_id"]}
    master_actions = ["refresh", "set_power", "set_brightness"]
    master_caps = ["connected", "stale", "power", "brightness", *master_actions]
    if device.presets:
        master_caps += ["preset", "activate_preset"]
        master_actions.append("activate_preset")
    entities = [
        {
            "id": entry["device_id"],
            "name": entry.get("alias") or device.info.name,
            "entity_type": "light",
            **common,
            "capabilities": master_caps,
            "available_commands": [
                {"id": item, "label": COMMANDS[item]["description"], "kind": "action"}
                for item in master_actions
            ],
            "attributes": {"scope": "master", "firmware_version": str(device.info.version or "unknown")},
        }
    ]
    for segment_id in sorted(device.state.segments):
        segment = device.state.segments[segment_id]
        caps, actions = _segment_capabilities(device, segment_id)
        entities.append(
            {
                "id": _segment_id(mac, segment_id),
                "name": segment.name or f"Segment {segment_id}",
                "entity_type": "light",
                **common,
                "capabilities": caps,
                "available_commands": [
                    {"id": item, "label": COMMANDS[item]["description"], "kind": "action"} for item in actions
                ],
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


def _publish(entry: dict[str, Any], device: Device, *, observed_at: float, source: str) -> bool:
    # Consecutive receipts may share a coarse Windows monotonic clock tick.
    if observed_at < float(entry.get("observed_at", 0)):
        return False
    mac = normalize_mac(device.info.mac_address)
    if mac != entry["mac"]:
        raise ValueError("WLED hardware identity changed at the configured host")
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
    return True


async def _persist() -> None:
    records = {
        str(key): {
            "mac": value.get("mac"),
            "device_id": value.get("device_id"),
            "last_good": value.get("last_good"),
            "segment_ids": value.get("segment_ids", []),
        }
        for key, value in registry.entries.items()
    }
    await asyncio.to_thread(save_state, records)
    persisted_state.clear()
    persisted_state.update(deepcopy(records))


async def restore_runtime_state() -> None:
    try:
        records = await asyncio.to_thread(load_state)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        logger.exception("wled_state_restore_failed")
        records = {}
    persisted_state.clear()
    persisted_state.update(records)


async def refresh_entry(entry: dict[str, Any], *, source: str = "poll") -> dict[str, Any]:
    async with entry["refresh_lock"]:
        try:
            device = await entry["client"].update()
            was_unavailable = entry.get("status") == "unavailable"
            _publish(entry, device, observed_at=time.monotonic(), source=source)
            _ensure_websocket_task(entry)
            if was_unavailable:
                append_runtime_event("wled.recovered", entry)
            return deepcopy(entry["last_good"])
        except (WLEDError, OSError, TimeoutError, ValueError):
            failures = int(entry.get("consecutive_failures", 0)) + 1
            first = entry.get("status") != "unavailable"
            entry["status"] = "unavailable"
            entry["consecutive_failures"] = failures
            state = deepcopy(entry.get("last_good") or {"master": {}, "segments": {}})
            state.update(
                {"connected": False, "stale": bool(entry.get("last_good")), "consecutive_failures": failures}
            )
            registry.update_state(str(entry["config_id"]), state, device_id=str(entry["device_id"]))
            if first:
                append_runtime_event("wled.unavailable", entry, {"reason": "device_unreachable"})
            return state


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
            await entry["client"].connect()
            entry["ws_active"] = True

            def receive(updated: Device) -> None:
                try:
                    _publish(entry, updated, observed_at=time.monotonic(), source="websocket")
                except ValueError:
                    entry["identity_mismatch"] = True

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


async def _stop_tasks(entry: dict[str, Any]) -> None:
    tasks = [entry.get("poll_task"), entry.get("ws_task")]
    for task in tasks:
        if isinstance(task, asyncio.Task):
            task.cancel()
    await entry["client"].disconnect()
    await asyncio.gather(*(task for task in tasks if isinstance(task, asyncio.Task)), return_exceptions=True)


async def apply_config(
    config: DeviceConfig, *, restored: bool = False, allow_unavailable: bool = False
) -> None:
    async with config_lock:
        config_id = str(config.config_id or config.id)
        existing = registry.get(config_id)
        if existing is None and len(registry.ids()) >= MAX_CONFIGS:
            raise ValueError("WLED configuration limit reached")
        candidate_client = client_factory(config.host)
        stored = persisted_state.get(config_id, {})
        expected_mac = str(existing.get("mac") if existing else stored.get("mac") or "")
        try:
            device = await candidate_client.update()
            mac = normalize_mac(device.info.mac_address)
            if expected_mac and mac != expected_mac:
                raise ValueError("WLED hardware identity does not match the configured device")
        except (WLEDError, OSError, TimeoutError):
            if not allow_unavailable or not expected_mac:
                raise ConnectionError("WLED device is unavailable") from None
            device = None
            mac = expected_mac
        identity = build_runtime_identity(config, integration_id=INTEGRATION_ID)
        entry: dict[str, Any] = {
            **identity,
            "config_id": config_id,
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
        if device is not None:
            _publish(entry, device, observed_at=time.monotonic(), source="config")
        else:
            entry["status"] = "unavailable"
            registry.update_state(
                config_id, deepcopy(entry.get("last_good") or {}), device_id=entry["device_id"]
            )
        if existing is not None:
            async with existing["command_lock"]:
                existing["retired"] = True
                await _stop_tasks(existing)
                registry.set(config_id, entry)
        else:
            registry.set(config_id, entry)
        await _persist()
        _start_tasks(entry)
        append_runtime_event("runtime.config.restored" if restored else "runtime.config.applied", entry)


async def remove_config(config_id: str) -> bool:
    async with config_lock:
        entry = registry.get(config_id)
        if entry is None:
            return False
        async with entry["command_lock"]:
            if registry.get(config_id) is not entry:
                return False
            entry["retired"] = True
            registry.remove(config_id)
            await _stop_tasks(entry)
        await _persist()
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


def _postcondition_matches(entry: dict[str, Any], segment_id: int | None, expected: tuple[str, Any]) -> bool:
    device: Device | None = entry.get("device")
    if device is None:
        return False
    name, value = expected
    if segment_id is None:
        master_observations: dict[str, Any] = {
            "power": bool(device.state.on),
            "brightness": _normalized_byte(device.state.brightness),
            "preset": device.state.preset_id,
        }
        return bool(master_observations.get(name) == value)
    segment = device.state.segments.get(segment_id)
    if segment is None:
        return False
    rgb, white = _normalized_color(segment.color.primary if segment.color else None)
    observations: dict[str, Any] = {
        "power": bool(segment.on),
        "brightness": _normalized_byte(segment.brightness),
        "rgb": rgb,
        "rgbw": [*rgb, white] if rgb is not None and white is not None else None,
        "cct": _normalized_byte(segment.cct),
        "effect": int(segment.effect_id),
        "palette": int(segment.palette_id),
        "speed": _normalized_byte(segment.speed),
        "intensity": _normalized_byte(segment.intensity),
    }
    return bool(observations.get(name) == value)


async def _reconcile_postcondition(
    entry: dict[str, Any], segment_id: int | None, expected: tuple[str, Any], *, source: str
) -> tuple[dict[str, Any], bool]:
    result: dict[str, Any] = {}
    for _attempt in range(POSTCONDITION_ATTEMPTS):
        result = await refresh_entry(entry, source=source)
        # A failed refresh retains the last device snapshot; it is not readback evidence.
        if entry.get("status") == "available" and _postcondition_matches(entry, segment_id, expected):
            return result, True
        await asyncio.sleep(0)
    return result, False


async def execute_command(
    entry: dict[str, Any], entity_id: str, command: str, params: dict[str, Any]
) -> dict[str, Any]:
    signature = json.dumps([entity_id, command, params], sort_keys=True, separators=(",", ":"))
    async with entry["command_lock"]:
        if entry.get("retired") or registry.get(str(entry["config_id"])) is not entry:
            raise RuntimeError("WLED configuration changed before the command could run")
        device: Device | None = entry.get("device")
        if device is None:
            raise RuntimeError("WLED state is unavailable")
        advertised = next((item for item in entities_for_entry(entry) if item["id"] == entity_id), None)
        if advertised is None or command not in {item["id"] for item in advertised["available_commands"]}:
            raise ValueError("Command is not available for this WLED entity")
        previous = entry.get("last_command")
        if previous and previous[0] == signature and time.monotonic() - previous[1] < 0.25:
            return deepcopy(previous[2])
        segment_id = advertised.get("attributes", {}).get("segment_id")
        client: SafeWLEDClient = entry["client"]
        expected: tuple[str, Any] | None = None
        write: Any = None
        if command == "refresh":
            result = await refresh_entry(entry, source="command")
        else:
            if command == "set_power":
                on = params.get("on")
                if type(on) is not bool:
                    raise ValueError("on must be a boolean")
                expected = ("power", on)
                write = client.master(on=on) if segment_id is None else client.segment(segment_id, on=on)
            elif command == "set_brightness":
                brightness = _bounded_byte(params.get("brightness"), "brightness")
                expected = ("brightness", brightness)
                write = (
                    client.master(brightness=brightness, on=True)
                    if segment_id is None
                    else client.segment(segment_id, brightness=brightness, on=True)
                )
            elif command == "set_color":
                if segment_id is None:
                    raise ValueError("Color targets a segment")
                segment = device.state.segments[segment_id]
                light = segment.light_capabilities or LightCapability.NONE
                if "cct" in params:
                    if LightCapability.COLOR_TEMPERATURE not in light:
                        raise ValueError("Segment does not support color temperature")
                    cct = _bounded_byte(params["cct"], "cct")
                    expected = ("cct", cct)
                    write = client.segment(segment_id, cct=cct, on=True)
                else:
                    color = params.get("rgbw", params.get("rgb"))
                    if not isinstance(color, list) or len(color) not in (3, 4):
                        raise ValueError("rgb or rgbw must contain three or four channels")
                    channels = tuple(_bounded_byte(item, "color channel") for item in color)
                    if len(channels) == 3 and LightCapability.RGB_COLOR not in light:
                        raise ValueError("Segment does not support RGB")
                    if len(channels) == 4 and LightCapability.WHITE_CHANNEL not in light:
                        raise ValueError("Segment does not support RGBW")
                    expected = ("rgb" if len(channels) == 3 else "rgbw", list(channels))
                    write = client.segment(segment_id, color_primary=channels, on=True)
            elif command == "set_effect":
                effect = _resolve_catalog(device.effects, params.get("effect"), "effect")
                expected = ("effect", effect)
                write = client.segment(int(segment_id), effect=effect, on=True)
            elif command == "set_palette":
                palette = _resolve_catalog(device.palettes, params.get("palette"), "palette")
                expected = ("palette", palette)
                write = client.segment(int(segment_id), palette=palette)
            elif command == "set_effect_speed":
                speed = _bounded_byte(params.get("speed"), "speed")
                expected = ("speed", speed)
                write = client.segment(int(segment_id), speed=speed)
            elif command == "set_effect_intensity":
                intensity = _bounded_byte(params.get("intensity"), "intensity")
                expected = ("intensity", intensity)
                write = client.segment(int(segment_id), intensity=intensity)
            elif command == "activate_preset":
                preset = _resolve_catalog(device.presets, params.get("preset"), "preset")
                expected = ("preset", preset)
                write = client.preset(preset)
            else:
                raise ValueError("Unsupported WLED command")
            try:
                await asyncio.wait_for(write, timeout=COMMAND_TIMEOUT_SECONDS)
            except (WLEDError, OSError, TimeoutError) as error:
                result, confirmed = await _reconcile_postcondition(
                    entry, segment_id, cast(tuple[str, Any], expected), source="ambiguous_write_reconcile"
                )
                if not confirmed:
                    raise RuntimeError("WLED command outcome is ambiguous after reconciliation") from error
                outcome = "confirmed_after_ambiguous_write"
            else:
                result, confirmed = await _reconcile_postcondition(
                    entry, segment_id, cast(tuple[str, Any], expected), source="read_after_write"
                )
                if not confirmed:
                    raise RuntimeError("WLED command postcondition was not observed")
                outcome = "confirmed"
        response = {
            "command": command,
            "entity_id": entity_id,
            "config_id": entry["config_id"],
            "state": result,
            "outcome": "read" if command == "refresh" else outcome,
        }
        entry["last_command"] = (signature, time.monotonic(), deepcopy(response))
        return response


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

        async def handler(request: Any, *, _command: str = command_name) -> dict[str, Any]:
            target = request.target if isinstance(request.target, dict) else {}
            config_id = str(request.config_id or target.get("config_id") or "")
            entity_id = str(request.entity_id or target.get("entity_id") or request.device_id or "")
            if not config_id or not entity_id:
                raise ValueError("A configured WLED entity target is required")
            return await execute_command(get_entry_or_404(config_id), entity_id, _command, dict(request.args))

        automations.action(command_name, label=str(definition["description"]))(handler)


_register_actions()


async def refresh_all() -> None:
    for entry in list(registry.entries.values()):
        await refresh_entry(entry)


starter.state.provide(refresh_all, source=INTEGRATION_ID)
