from __future__ import annotations

import asyncio
import hashlib
import inspect
import ipaddress
import logging
import os
import socket
from enum import Enum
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
logger = logging.getLogger(__name__)


class MideaSetupError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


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


class _SimulationOperationalMode(Enum):
    AUTO = 1
    COOL = 2
    HEAT = 3
    DRY = 4
    FAN_ONLY = 5


class _SimulationFanSpeed(Enum):
    SILENT = 20
    LOW = 40
    MEDIUM = 60
    HIGH = 80
    MAX = 100
    AUTO = 102


class _SimulationSwingMode(Enum):
    OFF = 0
    HORIZONTAL = 3
    VERTICAL = 12
    BOTH = 15


class _SimulationDevice:
    OperationalMode = _SimulationOperationalMode
    FanSpeed = _SimulationFanSpeed
    SwingMode = _SimulationSwingMode

    def __init__(self, identity: str) -> None:
        self.id = identity
        self.online = True
        self.power_state = True
        self.operational_mode = _SimulationOperationalMode.COOL
        self.supported_operation_modes = list(_SimulationOperationalMode)
        self.target_temperature = 22.0
        self.indoor_temperature = 24.0
        self.outdoor_temperature = 30.0
        self.fan_speed = _SimulationFanSpeed.MEDIUM
        self.supported_fan_speeds = list(_SimulationFanSpeed)
        self.swing_mode = _SimulationSwingMode.OFF
        self.supported_swing_modes = list(_SimulationSwingMode)
        self.supports_eco = True
        self.supports_turbo = True
        self.supports_freeze_protection = True
        self.eco = False
        self.turbo = False
        self.freeze_protection = False
        self.sleep = False
        self.min_target_temperature = 16
        self.max_target_temperature = 30
        self.beep = False

    async def get_capabilities(self) -> None:
        return None

    async def authenticate(self, _token: str, _key: str) -> None:
        return None

    async def apply(self) -> None:
        return None

    async def refresh(self) -> None:
        return None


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


class MideaLanClient:
    """Narrow, testable adapter around msmart-ng's async AC API."""

    def __init__(self, device: Any) -> None:
        self._device = device
        self.hardware_id = _stable_hardware_id(
            getattr(device, "id", None) or getattr(device, "device_id", None)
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
        if bool(token) != bool(key):
            raise MideaSetupError("incomplete_credentials")
        if os.getenv("MIDEA_SIMULATION_MODE", "").strip().lower() == "true" or host.startswith(
            "simulation://"
        ):
            identity = str(device_id or host.removeprefix("simulation://") or "simulated-ac")
            return cls(_SimulationDevice(identity))

        resolved_host = await resolve_local_host(host)
        timeout = max(
            1.0,
            float(os.getenv("MIDEA_CONNECT_TIMEOUT_SECONDS", DEFAULT_CONNECT_TIMEOUT_SECONDS)),
        )
        device = None
        connected = False
        try:
            async with asyncio.timeout(timeout):
                if device_id is None:
                    discover = import_module("msmart.discover").Discover
                    # The vendor default auto-connect obtains V3 credentials from cloud.
                    # This integration accepts local credentials only.
                    device = await discover.discover_single(resolved_host, auto_connect=False)
                    if device is None:
                        raise MideaSetupError("not_found")
                    if getattr(device, "ip", resolved_host) != resolved_host:
                        raise MideaSetupError("device_identity_mismatch")
                else:
                    air_conditioner = import_module("msmart.device").AirConditioner
                    device = air_conditioner(
                        ip=resolved_host,
                        port=port,
                        device_id=device_id,
                    )
                if getattr(device, "version", None) == 3 and not token:
                    raise MideaSetupError("credentials_required")
                if token and key:
                    await device.authenticate(token, key)
                await device.get_capabilities()
                await device.refresh()
                if not bool(getattr(device, "online", False)):
                    raise MideaSetupError("unavailable")
                # msmart-ng initializes supported=False until a valid response.
                if not bool(getattr(device, "supported", True)):
                    raise MideaSetupError("unsupported_device")
                client = cls(device)
                connected = True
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
            if device is not None and not connected:
                try:
                    await cls._close_device(device)
                except Exception as exc:  # noqa: BLE001 - preserve setup error/cancellation
                    logger.debug("midea_setup_close_failed error=%s", type(exc).__name__)

    async def close(self) -> None:
        await self._close_device(self._device)

    @staticmethod
    async def _close_device(device: Any) -> None:
        closer = getattr(device, "disconnect", None) or getattr(device, "close", None)
        if closer is None:
            # msmart-ng 2026 exposes no public Device/LAN close method.
            closer = getattr(getattr(device, "_lan", None), "_disconnect", None)
        if closer is None:
            return
        result = closer()
        if inspect.isawaitable(result):
            await result

    async def refresh(self) -> dict[str, Any]:
        await self._device.refresh()
        return self.snapshot()

    def snapshot(self) -> dict[str, Any]:
        state: dict[str, Any] = {
            "connected": bool(getattr(self._device, "online", True)),
            "power": bool(getattr(self._device, "power_state", False)),
        }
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
        preset_mode = "none"
        for preset, attribute, support_attribute in (
            ("eco", "eco", "supports_eco"),
            ("boost", "turbo", "supports_turbo"),
            ("away", "freeze_protection", "supports_freeze_protection"),
            ("sleep", "sleep", None),
        ):
            supported = support_attribute is None or bool(
                getattr(self._device, support_attribute, False)
            )
            if supported and bool(getattr(self._device, attribute, False)):
                preset_mode = preset
                break
        state["preset_mode"] = preset_mode
        state["hvac_action"] = _derived_hvac_action(state)
        return state

    async def execute(self, command: str, args: dict[str, Any]) -> dict[str, Any]:
        if command == "set_power":
            value = args.get("power", args.get("value"))
            if not isinstance(value, bool):
                raise ValueError("set_power requires a boolean power value")
            self._device.power_state = value
        elif command == "set_hvac_mode":
            mode = str(args.get("mode", args.get("value", ""))).strip().lower()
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
            temperature = _finite_number(args.get("temperature", args.get("value")))
            if temperature is None:
                raise ValueError("set_target_temperature requires a numeric temperature")
            minimum = _finite_number(getattr(self._device, "min_target_temperature", 16)) or 16
            maximum = _finite_number(getattr(self._device, "max_target_temperature", 30)) or 30
            if not minimum <= temperature <= maximum:
                raise ValueError(
                    f"Target temperature must be between {minimum:g} and {maximum:g} °C"
                )
            self._device.target_temperature = temperature
        elif command == "set_fan_mode":
            fan_mode = str(args.get("fan_mode", args.get("value", ""))).strip().lower()
            if fan_mode not in ALLOWED_FAN_MODES:
                raise ValueError(f"Unsupported fan mode: {fan_mode or 'empty'}")
            supported = _supported_names(self._device, "supported_fan_speeds")
            if fan_mode not in supported:
                raise ValueError(f"Fan mode is not supported by this device: {fan_mode}")
            self._device.fan_speed = _enum_member(self._device, "FanSpeed", fan_mode)
        elif command == "set_swing_mode":
            swing_mode = str(args.get("swing_mode", args.get("value", ""))).strip().lower()
            if swing_mode not in ALLOWED_SWING_MODES:
                raise ValueError(f"Unsupported swing mode: {swing_mode or 'empty'}")
            supported = _supported_names(self._device, "supported_swing_modes")
            if swing_mode not in supported:
                raise ValueError(f"Swing mode is not supported by this device: {swing_mode}")
            self._device.swing_mode = _enum_member(self._device, "SwingMode", swing_mode)
        elif command == "set_preset_mode":
            preset = str(args.get("preset_mode", args.get("value", ""))).strip().lower()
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

        self._device.beep = False
        await self._device.apply()
        await self._device.refresh()
        return self.snapshot()
