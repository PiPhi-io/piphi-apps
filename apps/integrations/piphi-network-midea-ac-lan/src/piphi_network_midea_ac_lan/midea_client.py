from __future__ import annotations

import asyncio
import hashlib
import inspect
import ipaddress
import logging
import os
import socket
from importlib import import_module
from math import isfinite
from typing import Any

ALLOWED_HVAC_MODES = {"auto", "cool", "heat", "dry", "fan_only"}
ALLOWED_FAN_MODES = {"auto", "silent", "low", "medium", "high", "max"}
ALLOWED_SWING_MODES = {"off", "vertical", "horizontal", "both"}
ALLOWED_PRESET_MODES = {"none", "sleep", "eco", "boost", "away"}
FAN_MODE_ORDER = ("auto", "silent", "low", "medium", "high", "max")
SWING_MODE_ORDER = ("off", "vertical", "horizontal", "both")
PRESET_MODE_ORDER = ("none", "sleep", "eco", "boost", "away")
DEFAULT_CONNECT_TIMEOUT_SECONDS = 10.0


class MideaSetupError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class WriteOutcomeUnknown(RuntimeError):
    """The write may have reached the device. Do not repeat it automatically."""


class DeviceReadback(dict[str, Any]):
    """Snapshot verified against a separate GetState response, not a write ACK."""


class _SingleWrite:
    """Limit msmart-ng apply() to one transport send and one attempt."""

    def __init__(self, lan: Any) -> None:
        self.lan = lan
        self.sent = False
        self.received = False

    async def send(self, data: bytes) -> list[bytes]:
        if self.sent:
            raise WriteOutcomeUnknown("Additional write blocked")
        self.sent = True
        frames = await self.lan.send(data, retries=1)
        self.received = bool(frames)
        return frames


def expected_change(command: str, args: dict[str, Any]) -> tuple[str, Any]:
    fields = {
        "set_power": ("power", "power"),
        "set_hvac_mode": ("mode", "hvac_mode"),
        "set_target_temperature": ("temperature", "target_temperature_c"),
        "set_fan_mode": ("fan_mode", "fan_mode"),
        "set_swing_mode": ("swing_mode", "swing_mode"),
        "set_preset_mode": ("preset_mode", "preset_mode"),
    }
    if command not in fields:
        raise ValueError(f"Unsupported command: {command}")
    argument, field = fields[command]
    value = args.get(argument, args.get("value"))
    if field == "power":
        if not isinstance(value, bool):
            raise ValueError("set_power requires a boolean power value")
    elif field == "target_temperature_c":
        value = _finite_number(value)
        if value is None:
            raise ValueError("set_target_temperature requires a numeric temperature")
    else:
        value = str(value).strip().lower() if value is not None else ""
    return field, value


def require_readback(snapshot: dict[str, Any], expected: tuple[str, Any]) -> None:
    field, value = expected
    actual = snapshot.get(field)
    if (
        snapshot.get("connected") is not True
        or snapshot.get("available", True) is not True
        or snapshot.get("stale", False) is not False
        or isinstance(actual, bool) != isinstance(value, bool)
        or actual != value
    ):
        raise WriteOutcomeUnknown("Midea write outcome unknown: matching readback unavailable")


def _stable_hardware_id(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise MideaSetupError("device_identity_unavailable")
    digest = hashlib.sha256(f"midea:{raw}".encode()).hexdigest()[:20]
    return f"midea-{digest}"


def _allowed_local_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return bool(address.is_private or address.is_link_local)


async def resolve_local_host(host: str) -> str:
    candidate = host.strip().strip("[]")
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError:
        loop = asyncio.get_running_loop()
        try:
            records = await asyncio.wait_for(
                loop.getaddrinfo(
                    candidate,
                    None,
                    family=socket.AF_UNSPEC,
                    type=socket.SOCK_STREAM,
                ),
                timeout=3.0,
            )
        except (OSError, TimeoutError) as exc:
            raise MideaSetupError("host_resolution_failed") from exc
        addresses = sorted({str(record[4][0]) for record in records})
        if not addresses or any(not _allowed_local_address(item) for item in addresses):
            raise MideaSetupError("non_local_address")
        return addresses[0]
    if not _allowed_local_address(str(address)):
        raise MideaSetupError("non_local_address")
    return str(address)


def _reject_simulation(host: str = "") -> None:
    if "MIDEA_SIMULATION_MODE" in os.environ or host.strip().lower().startswith("simulation://"):
        raise MideaSetupError("simulation_unsupported")


def _enum_name(value: Any) -> str | None:
    if value is None:
        return None
    name = getattr(value, "name", None)
    return str(name if name is not None else value).strip().lower()


def _finite_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not isfinite(number):
        return None
    return number


def _supported_names(device: Any, attribute: str) -> set[str]:
    values = getattr(device, attribute, None) or []
    return {name for value in values if (name := _enum_name(value))}


def _enum_member(device: Any, enum_name: str, member: str) -> Any:
    enum_type = getattr(device, enum_name, None)
    if enum_type is None:
        raise ValueError(f"The device library does not expose {enum_name}")
    try:
        return getattr(enum_type, member.upper())
    except AttributeError as exc:
        raise ValueError(f"Unsupported {enum_name}: {member}") from exc


def _derived_hvac_action(state: dict[str, Any]) -> str:
    if not state.get("power"):
        return "off"
    mode = str(state.get("hvac_mode") or "auto")
    if mode == "dry":
        return "drying"
    if mode == "fan_only":
        return "fan"
    indoor = _finite_number(state.get("indoor_temperature_c"))
    target = _finite_number(state.get("target_temperature_c"))
    if indoor is None or target is None:
        return "idle"
    if mode == "cool":
        return "cooling" if indoor > target + 0.5 else "idle"
    if mode == "heat":
        return "heating" if indoor < target - 0.5 else "idle"
    if mode == "auto":
        if indoor > target + 0.5:
            return "cooling"
        if indoor < target - 0.5:
            return "heating"
    return "idle"


async def _close_device(device: Any) -> None:
    closer = getattr(device, "disconnect", None) or getattr(device, "close", None)
    if closer is None:
        # msmart-ng 2026.x owns its socket on LAN, not AirConditioner.
        # _disconnect clears the protocol and safely handles an already closed LAN.
        closer = getattr(getattr(device, "_lan", None), "_disconnect", None)
    if closer is not None:
        result = closer()
        if inspect.isawaitable(result):
            await result


def _check_cancelled() -> None:
    # LAN.send can translate cancellation to a timeout that the AC then consumes.
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError


class MideaLanClient:
    """Narrow, testable adapter around msmart-ng's async AC API."""

    def __init__(self, device: Any) -> None:
        self._device = device
        self._closed = False
        self.hardware_id = self._current_hardware_id()

    def _current_hardware_id(self) -> str:
        return _stable_hardware_id(
            getattr(self._device, "id", None) or getattr(self._device, "device_id", None)
        )

    @classmethod
    async def connect(
        cls,
        *,
        host: str,
        port: int = 6444,
        device_id: int | None = None,
        token: str | None = None,
        key: str | None = None,
    ) -> MideaLanClient:
        _reject_simulation(host)
        if bool(token) != bool(key):
            raise MideaSetupError("incomplete_credentials")

        resolved_host = await resolve_local_host(host)
        timeout = max(
            1.0,
            float(os.getenv("MIDEA_CONNECT_TIMEOUT_SECONDS", DEFAULT_CONNECT_TIMEOUT_SECONDS)),
        )
        device = None
        try:
            async with asyncio.timeout(timeout):
                if device_id is None:
                    discover = import_module("msmart.discover").Discover
                    device = await discover.discover_single(resolved_host)
                    _check_cancelled()
                    if device is None:
                        raise MideaSetupError("not_found")
                else:
                    air_conditioner = import_module("msmart.device").AirConditioner
                    device = air_conditioner(
                        ip=resolved_host,
                        port=port,
                        device_id=device_id,
                    )
                if token and key:
                    await device.authenticate(token, key)
                    _check_cancelled()
                if not bool(getattr(device, "supported", True)):
                    raise MideaSetupError("unsupported_device")
                await device.get_capabilities()
                _check_cancelled()
                await device.refresh()
                _check_cancelled()
                client = cls(device)
            device = None  # Ownership transfers only after successful setup.
            return client
        except MideaSetupError:
            raise
        except TimeoutError as exc:
            raise MideaSetupError("timeout") from exc
        except Exception as exc:
            name = type(exc).__name__.lower()
            code = "invalid_auth" if "auth" in name else "unreachable"
            raise MideaSetupError(code) from exc
        finally:
            if device is not None:
                try:
                    await _close_device(device)
                except Exception as exc:
                    logging.getLogger(__name__).warning("Midea setup cleanup failed: %s", type(exc).__name__)

    async def close(self) -> None:
        if not self._closed:
            self._closed = True
            await _close_device(self._device)

    async def refresh(self) -> dict[str, Any]:
        _reject_simulation()
        result = await self._device.refresh()
        _check_cancelled()
        if result is False:
            raise MideaSetupError("unavailable")
        if self._current_hardware_id() != self.hardware_id:
            raise MideaSetupError("device_identity_mismatch")
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "connected": getattr(self._device, "online", None) is True,
        }
        power = getattr(self._device, "power_state", None)
        if isinstance(power, bool):
            state["power"] = power
        mode = _enum_name(getattr(self._device, "operational_mode", None))
        if mode:
            state["hvac_mode"] = mode
        for capability, attribute in (
            ("target_temperature_c", "target_temperature"),
            ("indoor_temperature_c", "indoor_temperature"),
            ("outdoor_temperature_c", "outdoor_temperature"),
        ):
            value = _finite_number(getattr(self._device, attribute, None))
            if value is not None:
                state[capability] = value
        fan_speed = getattr(self._device, "fan_speed", None)
        fan_mode = _enum_name(fan_speed)
        supported_fan_modes = _supported_names(self._device, "supported_fan_speeds")
        if supported_fan_modes:
            state["fan_modes_supported"] = ",".join(
                mode for mode in FAN_MODE_ORDER if mode in supported_fan_modes
            )
        if fan_mode and supported_fan_modes:
            state["fan_mode"] = fan_mode if fan_mode in ALLOWED_FAN_MODES else "custom"
        fan_value = _finite_number(getattr(fan_speed, "value", fan_speed))
        if fan_value is not None:
            state["fan_speed_percent"] = fan_value
        swing_mode = _enum_name(getattr(self._device, "swing_mode", None))
        supported_swing_modes = _supported_names(self._device, "supported_swing_modes")
        if supported_swing_modes:
            state["swing_modes_supported"] = ",".join(
                mode for mode in SWING_MODE_ORDER if mode in supported_swing_modes
            )
        if swing_mode in ALLOWED_SWING_MODES and supported_swing_modes - {"off"}:
            state["swing_mode"] = swing_mode
        supported_presets = {"none", "sleep"}
        if bool(getattr(self._device, "supports_eco", False)):
            supported_presets.add("eco")
        if bool(getattr(self._device, "supports_turbo", False)):
            supported_presets.add("boost")
        if bool(getattr(self._device, "supports_freeze_protection", False)):
            supported_presets.add("away")
        state["preset_modes_supported"] = ",".join(
            preset for preset in PRESET_MODE_ORDER if preset in supported_presets
        )
        active_presets = []
        presets_known = True
        for preset, attribute, support_attribute in (
            ("eco", "eco", "supports_eco"),
            ("boost", "turbo", "supports_turbo"),
            ("away", "freeze_protection", "supports_freeze_protection"),
            ("sleep", "sleep", None),
        ):
            supported = support_attribute is None or bool(
                getattr(self._device, support_attribute, False)
            )
            if supported:
                enabled = getattr(self._device, attribute, None)
                if not isinstance(enabled, bool):
                    presets_known = False
                elif enabled:
                    active_presets.append(preset)
        if presets_known and len(active_presets) <= 1:
            state["preset_mode"] = active_presets[0] if active_presets else "none"
        state["hvac_action"] = _derived_hvac_action(state)
        return state

    async def execute(self, command: str, args: dict[str, Any]) -> dict[str, Any]:
        _reject_simulation()
        if self._current_hardware_id() != self.hardware_id:
            raise MideaSetupError("device_identity_mismatch")
        expected = expected_change(command, args)
        _, value = expected
        if command == "set_power":
            self._device.power_state = value
        elif command == "set_hvac_mode":
            mode = value
            if mode not in ALLOWED_HVAC_MODES:
                raise ValueError(f"Unsupported HVAC mode: {mode or 'empty'}")
            supported = _supported_names(
                self._device, "supported_operation_modes"
            ) or _supported_names(self._device, "supported_modes")
            if mode not in supported:
                raise ValueError(f"HVAC mode is not supported by this device: {mode}")
            enum_type = self._device.OperationalMode
            self._device.operational_mode = getattr(enum_type, mode.upper())
        elif command == "set_target_temperature":
            temperature = value
            minimum = _finite_number(getattr(self._device, "min_target_temperature", 16)) or 16
            maximum = _finite_number(getattr(self._device, "max_target_temperature", 30)) or 30
            if not minimum <= temperature <= maximum:
                raise ValueError(
                    f"Target temperature must be between {minimum:g} and {maximum:g} °C"
                )
            self._device.target_temperature = temperature
        elif command == "set_fan_mode":
            fan_mode = value
            if fan_mode not in ALLOWED_FAN_MODES:
                raise ValueError(f"Unsupported fan mode: {fan_mode or 'empty'}")
            supported = _supported_names(self._device, "supported_fan_speeds")
            if fan_mode not in supported:
                raise ValueError(f"Fan mode is not supported by this device: {fan_mode}")
            self._device.fan_speed = _enum_member(self._device, "FanSpeed", fan_mode)
        elif command == "set_swing_mode":
            swing_mode = value
            if swing_mode not in ALLOWED_SWING_MODES:
                raise ValueError(f"Unsupported swing mode: {swing_mode or 'empty'}")
            supported = _supported_names(self._device, "supported_swing_modes")
            if swing_mode not in supported:
                raise ValueError(f"Swing mode is not supported by this device: {swing_mode}")
            self._device.swing_mode = _enum_member(self._device, "SwingMode", swing_mode)
        elif command == "set_preset_mode":
            preset = value
            if preset not in ALLOWED_PRESET_MODES:
                raise ValueError(f"Unsupported preset mode: {preset or 'empty'}")
            support_attributes = {
                "eco": "supports_eco",
                "boost": "supports_turbo",
                "away": "supports_freeze_protection",
            }
            support_attribute = support_attributes.get(preset)
            if support_attribute and not bool(getattr(self._device, support_attribute, False)):
                raise ValueError(f"Preset is not supported by this device: {preset}")
            current_mode = _enum_name(getattr(self._device, "operational_mode", None))
            allowed_for_mode = {
                "auto": {"none", "sleep", "eco", "boost"},
                "cool": {"none", "sleep", "eco", "boost"},
                "heat": {"none", "sleep", "boost", "away"},
                "dry": {"none", "eco"},
                "fan_only": {"none"},
            }
            if preset not in allowed_for_mode.get(current_mode or "", {"none"}):
                raise ValueError(
                    f"Preset {preset} is not available in {current_mode or 'unknown'} mode"
                )
            self._device.eco = preset == "eco"
            self._device.turbo = preset == "boost"
            self._device.freeze_protection = preset == "away"
            self._device.sleep = preset == "sleep"
        else:
            raise ValueError(f"Unsupported command: {command}")

        try:
            # The public sound/beep setter also queues a second property write.
            self._device._sound = False
            lan = self._device._lan
            write = _SingleWrite(lan)
            # msmart-ng 2026.11.1 Device._send_command otherwise uses LAN.send's
            # three attempts and swallows timeouts. Only wrap this locked apply.
            self._device._lan = write
            try:
                await self._device.apply()
            finally:
                self._device._lan = lan
            if not write.received:
                raise WriteOutcomeUnknown("Write acknowledgment unavailable")
            snapshot = await self._read_after_write(lan, expected)
            require_readback(snapshot, expected)
            return DeviceReadback(snapshot)
        except Exception as exc:
            raise WriteOutcomeUnknown("Midea write outcome unknown: readback unavailable") from exc

    async def _read_after_write(self, lan: Any, expected: tuple[str, Any]) -> dict[str, Any]:
        # refresh() returns None and online includes unrelated group responses.
        # LAN.send also returns queued frames; reject ambiguous batches and
        # control echoes rather than inferring state from the desired settings.
        _reject_simulation()
        ac = import_module("msmart.device.AC.command")
        frames = await lan.send(ac.GetStateCommand().tobytes(), retries=1)
        if len(frames) != 1 or frames[0][9] != ac.FrameType.QUERY:
            raise WriteOutcomeUnknown("Missing unambiguous query response")
        response = ac.Response.construct(frames[0])
        if (
            not isinstance(response, ac.StateResponse)
            or self._current_hardware_id() != self.hardware_id
            or not self._matches_response(response, *expected)
        ):
            raise WriteOutcomeUnknown("Missing matching device state")
        self._device._update_state(response)
        return self.snapshot()

    def _matches_response(self, response: Any, field: str, value: Any) -> bool:
        # Compare the decoded query before touching the mutable device cache.
        if field == "power":
            return response.power_on is value
        if field == "target_temperature_c":
            return _finite_number(response.target_temperature) == value
        if field == "preset_mode":
            flags = {
                "eco": response.eco,
                "boost": response.turbo,
                "sleep": response.sleep,
            }
            if response.freeze_protection is not None or self._device.supports_freeze_protection:
                flags["away"] = response.freeze_protection
            return all(flag is (value == preset) for preset, flag in flags.items())
        # Avoid get_from_value(), which substitutes defaults for unknown codes.
        enum_name, attribute = {
            "hvac_mode": ("OperationalMode", "operational_mode"),
            "fan_mode": ("FanSpeed", "fan_speed"),
            "swing_mode": ("SwingMode", "swing_mode"),
        }[field]
        return getattr(response, attribute) == _enum_member(self._device, enum_name, value).value
