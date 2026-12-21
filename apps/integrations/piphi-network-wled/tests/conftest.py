from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

import pytest
from wled import Device

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def isolated_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from piphi_network_wled import persistence

    monkeypatch.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(persistence, "_known_snapshots", set())
    monkeypatch.setattr(persistence, "storage_ready", None)


def load_device(name: str = "rgb") -> Device:
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    data["presets"] = json.loads((FIXTURES / "presets.json").read_text())
    return Device.from_dict(data)


def load_device_family(architecture: str, *, variant: str = "rgb") -> Device:
    """Build deterministic ESP8266/ESP32 variants from captured official API shapes."""
    data = json.loads((FIXTURES / f"{variant}.json").read_text())
    data["presets"] = json.loads((FIXTURES / "presets.json").read_text())
    info = data["info"]
    info["arch"] = architecture
    info["release"] = architecture.upper()
    if architecture == "esp8266":
        info["mac"] = "8266aabbccdd"
        info["name"] = f"WLED ESP8266 {variant.upper()}"
        info["ws"] = -1
        info["leds"]["maxseg"] = 16
    elif architecture == "esp32":
        info["mac"] = "32aabbccddee"
        info["name"] = f"WLED ESP32 {variant.upper()}"
        info["ws"] = 1
        info["leds"]["maxseg"] = 32
    else:
        raise ValueError(f"unsupported fixture architecture: {architecture}")
    return Device.from_dict(data)


class FakeClient:
    devices: ClassVar[dict[str, Device]] = {}
    errors: ClassVar[dict[str, Exception]] = {}

    def __init__(self, host: str) -> None:
        self.host = host
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.connected = False

    async def update(self) -> Device:
        self.last_observation = None
        if error := self.errors.get(self.host):
            raise error
        device = self.devices.setdefault(self.host, load_device())
        state = device.state
        self.last_observation = {
            "info": {"mac": device.info.mac_address},
            "state": {
                "on": state.on, "bri": state.brightness, "ps": state.preset_id,
                "seg": [
                    {
                        "id": s.segment_id, "on": s.on, "bri": s.brightness,
                        "col": [list(s.color.primary)] if s.color and s.color.primary else [],
                        "cct": s.cct, "fx": s.effect_id, "pal": s.palette_id,
                        "sx": s.speed, "ix": s.intensity,
                    }
                    for s in state.segments.values()
                ],
            },
        }
        return device

    async def connect(self) -> None:
        self.connected = True

    async def listen(self, callback) -> None:
        return None

    async def disconnect(self) -> None:
        self.connected = False

    async def master(self, **kwargs: Any) -> None:
        self.calls.append(("master", kwargs))
        device = await self.update()
        if "on" in kwargs:
            device.state.on = bool(kwargs["on"])
        if "brightness" in kwargs:
            device.state.brightness = int(kwargs["brightness"])

    async def segment(self, segment_id: int, **kwargs: Any) -> None:
        self.calls.append(("segment", {"segment_id": segment_id, **kwargs}))
        segment = (await self.update()).state.segments[segment_id]
        for source, target in (
            ("on", "on"),
            ("brightness", "brightness"),
            ("speed", "speed"),
            ("intensity", "intensity"),
            ("effect", "effect_id"),
            ("palette", "palette_id"),
            ("cct", "cct"),
        ):
            if source in kwargs:
                setattr(segment, target, kwargs[source])
        if "color_primary" in kwargs and segment.color is not None:
            segment.color.primary = tuple(kwargs["color_primary"])

    async def preset(self, preset: int | str) -> None:
        self.calls.append(("preset", {"preset": preset}))
        (await self.update()).state.preset_id = int(preset)


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch):
    from piphi_network_wled import state

    FakeClient.devices = {}
    FakeClient.errors = {}
    state.registry.recent_events.clear()
    monkeypatch.setattr(state, "client_factory", FakeClient)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)
    monkeypatch.setattr(state, "schedule_event_delivery", lambda **_kwargs: _done_task())
    return FakeClient


def _done_task():
    import asyncio

    async def done() -> None:
        return None

    return asyncio.create_task(done())
