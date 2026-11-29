from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from piphi_network_shelly import state
from piphi_network_shelly.shelly_client import ShellySnapshot

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "ha"


def load_ha_fixture(name: str = "2pm_gen3") -> ShellySnapshot:
    data = json.loads((FIXTURE_DIR / f"{name}.json").read_text())
    return ShellySnapshot(
        device_info=data["shelly"],
        config=data["config"],
        status=data["status"],
        methods=frozenset(
            {
                "Shelly.GetDeviceInfo",
                "Shelly.GetStatus",
                "Shelly.GetConfig",
                "Shelly.ListMethods",
                "Switch.Set",
            }
        ),
    )


class FakeShellyClient:
    def __init__(self, _config, snapshot: ShellySnapshot | None = None) -> None:
        self.current = deepcopy(snapshot or load_ha_fixture())
        self.callback: Callable[[str, dict[str, Any] | None], None] | None = None
        self.closed = False
        self.connect_count = 0
        self.snapshot_count = 0
        self.writes: list[tuple[int, bool]] = []
        self.fail_snapshot = False

    async def connect(self, callback) -> None:
        self.callback = callback
        self.closed = False
        self.connect_count += 1

    async def snapshot(self) -> ShellySnapshot:
        self.snapshot_count += 1
        if self.fail_snapshot:
            raise RuntimeError("snapshot failed")
        return deepcopy(self.current)

    async def set_switch(self, channel: int, on: bool) -> None:
        self.writes.append((channel, on))
        status = deepcopy(self.current.status)
        status[f"switch:{channel}"]["output"] = on
        self.current = ShellySnapshot(
            self.current.device_info, self.current.config, status, self.current.methods
        )

    async def close(self) -> None:
        self.closed = True

    def emit(self, method: str, params: dict[str, Any] | None) -> None:
        assert self.callback
        self.callback(method, params)


@pytest.fixture
def fake_clients(monkeypatch: pytest.MonkeyPatch):
    clients: list[FakeShellyClient] = []

    def factory(config):
        client = FakeShellyClient(config)
        clients.append(client)
        return client

    monkeypatch.setattr(state, "client_factory", factory)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)
    monkeypatch.setattr(state, "schedule_event_delivery", lambda **_kwargs: None)
    return clients


@pytest.fixture(autouse=True)
async def clean_runtime():
    await state.reset_runtime_state()
    object.__setattr__(state.runtime.auth, "container_id", "")
    object.__setattr__(state.runtime.auth, "internal_token", "")
    yield
    await state.reset_runtime_state()
    object.__setattr__(state.runtime.auth, "container_id", "")
    object.__setattr__(state.runtime.auth, "internal_token", "")
