from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from piphi_network_modbus import state
from piphi_network_modbus.schemas import DeviceConfig
from piphi_network_modbus.sidecar_client import SidecarError


def config(config_id: str, transport: str = "tcp") -> DeviceConfig:
    return DeviceConfig.model_validate(
        {
            "id": config_id,
            "host": "meter.local",
            "transport": transport,
            "serial_port": "/dev/serial/by-id/fixture",
            "poll_interval_seconds": 0,
            "points": [{"id": "value", "name": "Value", "unit_id": 1, "address": 0}],
        }
    )


def healthy_snapshot() -> dict:
    return {
        "connected": True,
        "points": [
            {
                "id": "value",
                "name": "Value",
                "unit_id": 1,
                "data_type": "uint16",
                "value": 42,
                "quality": "good",
            }
        ],
    }


@pytest.fixture
def clients(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("PIPHI_ENV", "test")
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("PIPHI_MODBUS_PROFILE_TRUST_ANCHOR", raising=False)
    monkeypatch.setenv(
        "PIPHI_MODBUS_PULSE_JOURNAL_PATH", str(tmp_path / "pulse-resets.sqlite3")
    )
    network = AsyncMock()
    network.snapshot.side_effect = lambda *_args: healthy_snapshot()
    serial = AsyncMock()
    serial.snapshot.side_effect = lambda *_args: healthy_snapshot()
    monkeypatch.setattr(state, "tcp_client_factory", lambda *_args, **_kwargs: network)
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: serial)
    return network, serial


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [
        SidecarError("snapshot_failed"),
        ValueError("serial_configuration_probe_failed"),
        asyncio.CancelledError(),
    ],
    ids=["snapshot-error", "disconnected-probe", "cancelled"],
)
async def test_failed_network_to_serial_replacement_removes_candidate_bus_and_preserves_network_config(
    clients, failure: BaseException
) -> None:
    network, serial = clients
    config_id = "network-to-serial-rollback"
    await state.apply_config(config(config_id))
    previous_entry = deepcopy(state.registry.get(config_id))
    previous_models = deepcopy(state.point_models[config_id])
    if isinstance(failure, ValueError):
        serial.snapshot.side_effect = None
        serial.snapshot.return_value = {"connected": False}
    else:
        serial.snapshot.side_effect = failure
    try:
        with pytest.raises(type(failure), match=str(failure) or "^$") as raised:
            await state.apply_config(config(config_id, "rtu_sidecar"))

        if not isinstance(failure, ValueError):
            assert raised.value is failure
        serial.deconfigure.assert_awaited_once_with(config_id)
        assert state.registry.get(config_id) == previous_entry
        assert state.point_models[config_id] == previous_models
        assert state.tcp_clients[config_id] is network
        assert config_id not in state.sidecar_clients
        assert config_id not in state.sidecar_replay
        network.close.assert_not_awaited()
        refreshed = await state.sync_tcp_entry(state.registry.get(config_id), network)
        assert refreshed["points"]["value"]["point_value"] == 42
    finally:
        await state.remove_config(config_id)


@pytest.mark.anyio
@pytest.mark.parametrize("previous_transport", [None, "rtu_sidecar", "ascii_sidecar"])
@pytest.mark.parametrize("cancelled", [False, True], ids=["error", "cancelled"])
async def test_failed_serial_replacement_restores_owned_bus_or_removes_initial_candidate(
    clients, previous_transport: str | None, cancelled: bool
) -> None:
    _, serial = clients
    config_id = "serial-rollback"
    previous = config(config_id, previous_transport) if previous_transport else None
    if previous is not None:
        await state.apply_config(previous)
    previous_entry = deepcopy(state.registry.get(config_id))
    serial.reset_mock()
    failure = asyncio.CancelledError() if cancelled else SidecarError("snapshot_failed")
    serial.snapshot.side_effect = failure
    try:
        with pytest.raises(type(failure)) as raised:
            await state.apply_config(config(config_id, "rtu_sidecar"))

        assert raised.value is failure
        assert state.registry.get(config_id) == previous_entry
        if previous is None:
            serial.deconfigure.assert_awaited_once_with(config_id)
            assert config_id not in state.sidecar_clients
        else:
            serial.deconfigure.assert_not_awaited()
            assert serial.configure.await_count == 2
            assert serial.configure.await_args.args == (
                state.sidecar_config_payload(previous),
            )
            assert state.sidecar_clients[config_id] is serial
    finally:
        await state.remove_config(config_id)


@pytest.mark.anyio
async def test_candidate_cleanup_failure_preserves_original_replacement_error(
    clients, caplog: pytest.LogCaptureFixture
) -> None:
    network, serial = clients
    config_id = "network-to-serial-cleanup-failure"
    await state.apply_config(config(config_id))
    previous_entry = deepcopy(state.registry.get(config_id))
    failure = SidecarError("snapshot_failed")
    serial.snapshot.side_effect = failure
    serial.deconfigure.side_effect = SidecarError("private cleanup failure")
    try:
        with pytest.raises(SidecarError) as raised:
            await state.apply_config(config(config_id, "rtu_sidecar"))

        assert raised.value is failure
        serial.deconfigure.assert_awaited_once_with(config_id)
        assert state.registry.get(config_id) == previous_entry
        assert state.tcp_clients[config_id] is network
        network.close.assert_not_awaited()
        assert "modbus_sidecar_rollback_failed" in caplog.text
        assert "private cleanup failure" not in caplog.text
    finally:
        await state.remove_config(config_id)
