from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

import pytest
from wled import Device

FIXTURES = Path(__file__).parent / "fixtures"


def load_device(name: str = "rgb") -> Device:
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    data["presets"] = json.loads((FIXTURES / "presets.json").read_text())
    return Device.from_dict(data)


class FakeClient:
    devices: ClassVar[dict[str, Device]] = {}
    errors: ClassVar[dict[str, Exception]] = {}

    def __init__(self, host: str) -> None:
        self.host = host
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.connected = False

    async def update(self) -> Device:
        if error := self.errors.get(self.host):
            raise error
        return self.devices.setdefault(self.host, load_device())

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

    async def preset(self, preset: int | str) -> None:
        self.calls.append(("preset", {"preset": preset}))
        (await self.update()).state.preset_id = int(preset)


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from piphi_network_wled import state

    FakeClient.devices = {}
    FakeClient.errors = {}
    monkeypatch.setattr(state, "client_factory", FakeClient)
    monkeypatch.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)
    monkeypatch.setattr(state, "schedule_event_delivery", lambda **_kwargs: _done_task())
    return FakeClient


def _done_task():
    import asyncio

    async def done() -> None:
        return None

    return asyncio.create_task(done())
