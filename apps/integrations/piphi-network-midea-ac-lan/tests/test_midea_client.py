from __future__ import annotations

import asyncio
from enum import Enum
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from msmart.const import DeviceType, FrameType
from msmart.device import AirConditioner
from msmart.frame import Frame

from piphi_network_midea_ac_lan import midea_client
from piphi_network_midea_ac_lan.midea_client import MideaLanClient, MideaSetupError


class OperationalMode(Enum):
    AUTO = 1
    COOL = 2
    HEAT = 3
    DRY = 4
    FAN_ONLY = 5


class FanSpeed(Enum):
    SILENT = 20
    LOW = 40
    MEDIUM = 60
    HIGH = 80
    MAX = 100
    AUTO = 102


class SwingMode(Enum):
    OFF = 0
    HORIZONTAL = 3
    VERTICAL = 12
    BOTH = 15


class FakeDevice:
    OperationalMode = OperationalMode
    FanSpeed = FanSpeed
    SwingMode = SwingMode

    def __init__(self) -> None:
        self.id = 123456789
        self.online = True
        self.power_state = True
        self.operational_mode = OperationalMode.COOL
        self.supported_operation_modes = list(OperationalMode)
        self.target_temperature = 22.5
        self.indoor_temperature = 24.0
        self.outdoor_temperature = 31.0
        self.fan_speed = FanSpeed.MEDIUM
        self.supported_fan_speeds = [FanSpeed.AUTO, FanSpeed.MEDIUM, FanSpeed.HIGH]
        self.swing_mode = SwingMode.OFF
        self.supported_swing_modes = [SwingMode.OFF, SwingMode.BOTH]
        self.supports_eco = True
        self.supports_turbo = True
        self.supports_freeze_protection = False
        self.eco = False
        self.turbo = False
        self.freeze_protection = False
        self.sleep = False
        self.min_target_temperature = 16
        self.max_target_temperature = 30
        self.beep = True
        self.apply_calls = 0
        self.refresh_calls = 0
        self.capability_calls = 0
        self.auth: tuple[str, str] | None = None

    async def apply(self) -> None:
        self.apply_calls += 1

    async def refresh(self) -> None:
        self.refresh_calls += 1

    async def get_capabilities(self) -> None:
        self.capability_calls += 1

    async def authenticate(self, token: str, key: str) -> None:
        self.auth = (token, key)


def test_snapshot_normalizes_common_climate_state() -> None:
    state = MideaLanClient(FakeDevice()).snapshot()
    assert state == {
        "connected": True,
        "power": True,
        "hvac_mode": "cool",
        "hvac_action": "cooling",
        "target_temperature_c": 22.5,
        "indoor_temperature_c": 24.0,
        "outdoor_temperature_c": 31.0,
        "fan_speed_percent": 60.0,
        "fan_mode": "medium",
        "fan_modes_supported": "auto,medium,high",
        "swing_mode": "off",
        "swing_modes_supported": "off,both",
        "preset_mode": "none",
        "preset_modes_supported": "none,sleep,eco,boost",
    }


@pytest.mark.anyio
async def test_legacy_flag_blocks_cached_device_reads_and_writes(monkeypatch) -> None:
    peer = FakeDevice()
    client = MideaLanClient(peer)
    monkeypatch.setenv("MIDEA_SIMULATION_MODE", "true")
    with pytest.raises(MideaSetupError, match="simulation_unsupported"):
        await client.refresh()
    with pytest.raises(MideaSetupError, match="simulation_unsupported"):
        await client.execute("set_power", {"power": False})
    assert peer.power_state is True
    assert peer.apply_calls == peer.refresh_calls == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    "command,args",
    [
        ("set_power", {"power": False}),
        ("set_hvac_mode", {"mode": "heat"}),
        ("set_target_temperature", {"temperature": 23.5}),
        ("set_fan_mode", {"fan_mode": "high"}),
        ("set_swing_mode", {"swing_mode": "both"}),
        ("set_preset_mode", {"preset_mode": "sleep"}),
    ],
)
async def test_online_noop_refresh_is_not_independent_evidence(command, args):
    device = FakeDevice()
    with pytest.raises(midea_client.WriteOutcomeUnknown):
        await MideaLanClient(device).execute(command, args)
    assert device.apply_calls <= 1


def state_frame(kind=FrameType.QUERY, *, power=False, mode=4, fan=80, swing=15):
    # Synthetic 0xC0 payload: 23.5 C, turbo, with an independent frame checksum.
    payload = bytearray(23)
    payload[:4] = bytes([0xC0, int(power), (mode << 5) | 0x17, fan])
    payload[7] = swing
    payload[8] = 0x20
    payload.append(Frame.checksum(payload))
    return Frame(DeviceType.AIR_CONDITIONER, kind).tobytes(payload)


def vendor_device(*responses):
    device = AirConditioner(ip="192.0.2.1", port=6444, device_id=123)
    device._lan = SimpleNamespace(send=AsyncMock(side_effect=responses))
    return device


@pytest.mark.anyio
async def test_commands_apply_then_read_back_device_state() -> None:
    device = vendor_device(*([[state_frame(FrameType.CONTROL)], [state_frame()]] * 6))
    client = MideaLanClient(device)

    power = await client.execute("set_power", {"power": False})
    mode = await client.execute("set_hvac_mode", {"mode": "heat"})
    target = await client.execute("set_target_temperature", {"temperature": 23.5})
    fan = await client.execute("set_fan_mode", {"fan_mode": "high"})
    swing = await client.execute("set_swing_mode", {"swing_mode": "both"})
    preset = await client.execute("set_preset_mode", {"preset_mode": "boost"})

    assert power["power"] is False
    assert mode["hvac_mode"] == "heat"
    assert target["target_temperature_c"] == 23.5
    assert fan["fan_mode"] == "high"
    assert swing["swing_mode"] == "both"
    assert preset["preset_mode"] == "boost"
    sends = device._lan.send.await_args_list
    assert [call.args[0][9] for call in sends] == [FrameType.CONTROL, FrameType.QUERY] * 6
    assert all(call.kwargs["retries"] == 1 for call in sends)
    assert device.sound is False


@pytest.mark.anyio
@pytest.mark.parametrize(
    "readback",
    [
        [state_frame(power=True)],
        [],
        [state_frame(FrameType.CONTROL)],
        [state_frame(FrameType.REPORT)],
        [state_frame(), state_frame()],
        [state_frame()[:-1]],
        TimeoutError(),
    ],
)
async def test_apply_ack_is_not_query_evidence(readback) -> None:
    device = vendor_device([state_frame(FrameType.CONTROL)], readback)
    with pytest.raises(midea_client.WriteOutcomeUnknown):
        await MideaLanClient(device).execute("set_power", {"power": False})
    assert device._lan.send.await_count == 2


@pytest.mark.anyio
async def test_vendor_swallowed_write_timeout_is_not_retried():
    device = vendor_device(TimeoutError())
    with pytest.raises(midea_client.WriteOutcomeUnknown):
        await MideaLanClient(device).execute("set_power", {"power": False})
    device._lan.send.assert_awaited_once()
    assert device._lan.send.await_args.kwargs["retries"] == 1


@pytest.mark.anyio
async def test_invalid_swing_code_does_not_confirm_vendor_default_off():
    device = vendor_device([state_frame(FrameType.CONTROL)], [state_frame(swing=1)])
    with pytest.raises(midea_client.WriteOutcomeUnknown):
        await MideaLanClient(device).execute("set_swing_mode", {"swing_mode": "off"})


@pytest.mark.anyio
async def test_local_state_cannot_override_decoded_query(monkeypatch):
    device = vendor_device([state_frame(FrameType.CONTROL)], [state_frame(power=True)])
    monkeypatch.setattr(device, "_update_state", lambda response: None)
    with pytest.raises(midea_client.WriteOutcomeUnknown):
        await MideaLanClient(device).execute("set_power", {"power": False})


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("command", "args", "message"),
    [
        ("set_power", {"power": "yes"}, "boolean"),
        ("set_hvac_mode", {"mode": "turbo"}, "Unsupported HVAC mode"),
        ("set_target_temperature", {"temperature": 42}, "between 16 and 30"),
        ("set_fan_mode", {"fan_mode": "turbo"}, "Unsupported fan mode"),
        ("set_fan_mode", {"fan_mode": "low"}, "not supported"),
        ("set_swing_mode", {"swing_mode": "diagonal"}, "Unsupported swing mode"),
        ("set_swing_mode", {"swing_mode": "vertical"}, "not supported"),
        ("set_preset_mode", {"preset_mode": "party"}, "Unsupported preset mode"),
        ("set_preset_mode", {"preset_mode": "away"}, "not supported"),
    ],
)
async def test_commands_reject_invalid_values(command: str, args: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        await MideaLanClient(FakeDevice()).execute(command, args)


@pytest.mark.anyio
async def test_commands_reject_model_or_mode_incompatible_options() -> None:
    device = FakeDevice()
    device.supported_operation_modes = [OperationalMode.AUTO, OperationalMode.COOL]
    client = MideaLanClient(device)
    with pytest.raises(ValueError, match="HVAC mode is not supported"):
        await client.execute("set_hvac_mode", {"mode": "heat"})
    device.operational_mode = OperationalMode.FAN_ONLY
    with pytest.raises(ValueError, match="not available in fan_only mode"):
        await client.execute("set_preset_mode", {"preset_mode": "sleep"})


def test_hvac_action_is_derived_and_never_presented_as_direct_device_state() -> None:
    device = FakeDevice()
    client = MideaLanClient(device)
    assert client.snapshot()["hvac_action"] == "cooling"
    device.target_temperature = 24
    assert client.snapshot()["hvac_action"] == "idle"
    device.operational_mode = OperationalMode.HEAT
    device.target_temperature = 26
    assert client.snapshot()["hvac_action"] == "heating"
    device.power_state = False
    assert client.snapshot()["hvac_action"] == "off"


@pytest.mark.anyio
async def test_connect_discovers_authenticates_and_hashes_identity(monkeypatch) -> None:
    device = FakeDevice()

    class Discover:
        @staticmethod
        async def discover_single(host: str):
            assert host == "192.168.1.40"
            return device

    monkeypatch.setattr(
        midea_client, "import_module", lambda _name: type("M", (), {"Discover": Discover})
    )
    client = await MideaLanClient.connect(
        host="192.168.1.40",
        token="token",
        key="key",
    )
    assert client.hardware_id.startswith("midea-")
    assert device.auth == ("token", "key")
    assert device.capability_calls == 1
    assert device.refresh_calls == 1


@pytest.mark.anyio
async def test_connect_rejects_incomplete_credentials_and_missing_device(monkeypatch) -> None:
    with pytest.raises(MideaSetupError, match="incomplete_credentials"):
        await MideaLanClient.connect(host="192.168.1.41", token="token")

    class Discover:
        @staticmethod
        async def discover_single(_host: str):
            return None

    monkeypatch.setattr(
        midea_client, "import_module", lambda _name: type("M", (), {"Discover": Discover})
    )
    with pytest.raises(MideaSetupError, match="not_found"):
        await MideaLanClient.connect(host="192.168.1.41")


@pytest.mark.anyio
async def test_connect_rejects_unsupported_device_and_maps_auth_errors(monkeypatch) -> None:
    unsupported = FakeDevice()
    unsupported.supported = False

    class DiscoverUnsupported:
        @staticmethod
        async def discover_single(_host: str):
            return unsupported

    monkeypatch.setattr(
        midea_client,
        "import_module",
        lambda _name: type("M", (), {"Discover": DiscoverUnsupported}),
    )
    with pytest.raises(MideaSetupError, match="unsupported_device"):
        await MideaLanClient.connect(host="192.168.1.42")

    class AuthenticationError(Exception):
        pass

    class DiscoverAuth:
        @staticmethod
        async def discover_single(_host: str):
            raise AuthenticationError

    monkeypatch.setattr(
        midea_client,
        "import_module",
        lambda _name: type("M", (), {"Discover": DiscoverAuth}),
    )
    with pytest.raises(MideaSetupError, match="invalid_auth"):
        await MideaLanClient.connect(host="192.168.1.42")


@pytest.mark.anyio
@pytest.mark.parametrize("stage", ["authenticate", "get_capabilities", "refresh"])
@pytest.mark.parametrize("outcome", ["cancel", "error"])
async def test_connect_releases_vendor_lan_before_handoff(monkeypatch, stage, outcome):
    device = AirConditioner(ip="192.168.1.40", port=6444, device_id=1234)
    device._supported = True
    protocol = SimpleNamespace(disconnect=Mock())
    device._lan._protocol = protocol
    started = asyncio.Event()

    async def fail(*args):
        if outcome == "error":
            raise OSError("offline")
        started.set()
        await asyncio.Event().wait()

    for method in ("authenticate", "get_capabilities", "refresh"):
        monkeypatch.setattr(device, method, fail if method == stage else AsyncMock(return_value=None))
    monkeypatch.setattr("msmart.device.AirConditioner", lambda **kwargs: device)
    async with asyncio.timeout(3):
        task = asyncio.create_task(MideaLanClient.connect(
            host="192.168.1.40", device_id=1234, token="unit", key="unit"
        ))
        if outcome == "cancel":
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(MideaSetupError, match="unreachable"):
                await task
    protocol.disconnect.assert_called_once_with()
    assert device._lan._protocol is None


@pytest.mark.anyio
@pytest.mark.parametrize("phase", ["connect", "refresh"])
async def test_preserves_cancellation_when_vendor_converts_it_to_timeout(monkeypatch, phase):
    device = AirConditioner(ip="192.168.1.40", port=6444, device_id=1234)
    device._supported = True
    protocol = SimpleNamespace(disconnect=Mock())
    device._lan._protocol = protocol
    started = asyncio.Event()

    async def send(data):
        if started.is_set():
            return []
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError as exc:
            # msmart-ng LAN.send disconnects and translates cancelled reads.
            device._lan._disconnect()
            raise TimeoutError from exc

    monkeypatch.setattr(device._lan, "send", send)
    if phase == "connect":
        monkeypatch.setattr(device, "refresh", AsyncMock())
        monkeypatch.setattr("msmart.device.AirConditioner", lambda **kwargs: device)
        operation = MideaLanClient.connect(host="192.168.1.40", device_id=1234)
    else:
        client = MideaLanClient(device)
        operation = client.refresh()
    async with asyncio.timeout(3):
        task = asyncio.create_task(operation)
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    if phase == "connect":
        device.refresh.assert_not_awaited()
    else:
        await client.close()
    protocol.disconnect.assert_called_once_with()


@pytest.mark.anyio
async def test_connect_transfers_discovered_transport_once(monkeypatch):
    device = AirConditioner(ip="192.168.1.40", port=6444, device_id=1234)
    device._supported = True
    protocol = SimpleNamespace(disconnect=Mock())
    device._lan._protocol = protocol
    monkeypatch.setattr(device, "get_capabilities", AsyncMock(return_value=None))
    monkeypatch.setattr(device, "refresh", AsyncMock(return_value=None))
    monkeypatch.setattr("msmart.discover.Discover.discover_single", AsyncMock(return_value=device))
    client = await MideaLanClient.connect(host="192.168.1.40")
    protocol.disconnect.assert_not_called()
    await client.close()
    await client.close()
    protocol.disconnect.assert_called_once_with()


@pytest.mark.anyio
async def test_close_supports_async_vendor_cleanup() -> None:
    device = FakeDevice()
    closed = False

    async def disconnect() -> None:
        nonlocal closed
        closed = True

    device.disconnect = disconnect
    await MideaLanClient(device).close()
    assert closed is True
