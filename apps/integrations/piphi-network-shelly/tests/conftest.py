from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from piphi_runtime_kit_python import SQLiteAutomationIdempotencyStore

from piphi_network_shelly import state
from piphi_network_shelly.shelly_client import ShellySnapshot

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "ha"


@pytest.fixture
def managed_headers(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "shelly-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-secret")
    return {"X-Container-Id": "shelly-container", "X-PiPhi-Integration-Token": "runtime-secret"}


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
        self.fail_readback = False
        self.unexpected_snapshot_failures = 0
        self.fail_write = False
        self.preserve_write_state = False

    async def connect(self, callback) -> None:
        self.callback = callback
        self.closed = False
        self.connect_count += 1

    async def snapshot(self) -> ShellySnapshot:
        self.snapshot_count += 1
        if self.unexpected_snapshot_failures:
            self.unexpected_snapshot_failures -= 1
            raise ValueError("unexpected malformed snapshot")
        if self.fail_snapshot:
            raise RuntimeError("snapshot failed")
        return deepcopy(self.current)

    async def set_switch(
        self, channel: int, on: bool, *, expected_mac: str, on_dispatch: Callable[[], None]
    ) -> ShellySnapshot:
        on_dispatch()
        self.writes.append((channel, on))
        if self.fail_readback:
            self.fail_snapshot = True
        if self.fail_write:
            raise TimeoutError("write outcome unknown")
        if self.preserve_write_state:
            return await self.snapshot()
        status = deepcopy(self.current.status)
        status[f"switch:{channel}"]["output"] = on
        self.current = ShellySnapshot(
            self.current.device_info, self.current.config, status, self.current.methods
        )
        return await self.snapshot()

    async def close(self) -> None:
        self.closed = True

    def emit(self, method: str, params: dict[str, Any] | None) -> None:
        assert self.callback
        self.callback(method, params)


def _fake_client_factory(monkeypatch: pytest.MonkeyPatch) -> list[FakeShellyClient]:
    clients: list[FakeShellyClient] = []

    def factory(config):
        client = FakeShellyClient(config)
        clients.append(client)
        return client

    monkeypatch.setattr(state, "client_factory", factory)
    return clients


@pytest.fixture
def fake_clients(monkeypatch: pytest.MonkeyPatch):
    clients = _fake_client_factory(monkeypatch)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)
    monkeypatch.setattr(state, "schedule_event_delivery", lambda **_kwargs: None)
    return clients


@pytest.fixture
def fake_clients_with_delivery(monkeypatch: pytest.MonkeyPatch):
    return _fake_client_factory(monkeypatch)


@pytest.fixture(autouse=True)
async def clean_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    await state.reset_runtime_state()
    monkeypatch.setattr(
        state.automations,
        "idempotency_store",
        SQLiteAutomationIdempotencyStore(tmp_path / "automation-actions.sqlite3"),
    )
    object.__setattr__(state.runtime.auth, "container_id", "")
    object.__setattr__(state.runtime.auth, "internal_token", "")
    yield
    await state.reset_runtime_state()
    object.__setattr__(state.runtime.auth, "container_id", "")
    object.__setattr__(state.runtime.auth, "internal_token", "")
