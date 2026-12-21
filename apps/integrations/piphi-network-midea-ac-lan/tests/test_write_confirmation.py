from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from piphi_network_midea_ac_lan import state
from piphi_network_midea_ac_lan.main import app
from piphi_network_midea_ac_lan.schemas import DeviceConfig


async def configured_client():
    await state.apply_config(DeviceConfig(id="ac", host="192.0.2.1", controls_enabled=True))
    return state.runtime_data.clients["ac"]


async def command(**payload):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.post("/command", json={"config_id": "ac", **payload})
        assert response.status_code == 200
        return response.json()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "action,argument,requested,field,observed",
    [
        ("set_power", "power", False, "power", True),
        ("set_hvac_mode", "mode", "heat", "hvac_mode", "cool"),
        ("set_target_temperature", "temperature", 23.5, "target_temperature_c", 23),
        ("set_fan_mode", "fan_mode", "high", "fan_mode", "low"),
        ("set_swing_mode", "swing_mode", "both", "swing_mode", "off"),
        ("set_preset_mode", "preset_mode", "sleep", "preset_mode", "none"),
    ],
)
async def test_connected_write_echo_requires_matching_refresh(
    action, argument, requested, field, observed
):
    peer = await configured_client()
    peer.execute = AsyncMock(return_value={"connected": True, field: requested})
    peer.refresh = AsyncMock(return_value={"connected": True, field: observed})
    result = await command(command=action, args={argument: requested})
    assert result["status"] == "failed"
    assert result["metadata"]["outcome"] == "unknown"
    assert result["retryable"] is False
    peer.execute.assert_awaited_once()
    peer.refresh.assert_awaited_once()
    assert state.registry.state_snapshots["ac"]["state"]["stale"] is True
    assert not any(
        e["event_type"] == "runtime.command.received" for e in state.registry.recent_events
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "readback",
    [
        {"connected": True},
        {"connected": True, "power": 0},
        {"connected": True, "power": False, "stale": True},
        {"connected": True, "power": False, "device_id": "other"},
        {"connected": False, "power": False},
        TimeoutError(),
        ValueError(),
    ],
)
async def test_uncertain_readback_is_not_retried(readback):
    peer = await configured_client()
    peer.execute = AsyncMock(return_value={"connected": True})
    peer.refresh = AsyncMock(side_effect=[readback])
    result = await command(command="set_power", args={"value": False})
    assert result["status"] == "failed"
    assert result["metadata"]["outcome"] == "unknown"
    assert result["retryable"] is False
    peer.execute.assert_awaited_once()


@pytest.mark.anyio
async def test_conflicting_target_rejected_before_write():
    peer = await configured_client()
    peer.execute = AsyncMock()
    result = await command(command="set_power", args={"power": False}, target={"config_id": "other"})
    assert result["status"] == "failed"
    peer.execute.assert_not_awaited()


@pytest.mark.anyio
async def test_only_refreshed_state_is_published():
    peer = await configured_client()
    peer.execute = AsyncMock(return_value={"connected": True})
    peer.refresh = AsyncMock(return_value={"connected": True, "power": False})
    result = await command(command="set_power", args={"power": False})
    assert result["status"] == "success"
    assert result["state"]["power"] is False


@pytest.mark.anyio
async def test_uncertain_write_is_replayed_without_resending_and_poll_restores():
    peer = await configured_client()
    peer.execute = AsyncMock(side_effect=TimeoutError())
    payload = {"command": "set_power", "args": {"power": False}, "idempotency_key": uuid4().hex}
    first = await command(**payload)
    assert first["status"] == "failed"
    assert first["metadata"]["outcome"] == "unknown"
    assert first["retryable"] is False
    replay = await command(**payload)
    assert replay["replayed"] is True
    assert replay["metadata"]["outcome"] == "unknown"
    for override in ({"device_id": "other"}, {"args": {"power": True}}):
        conflict = await command(**{**payload, **override})
        assert conflict["status"] == "failed"
        assert "Idempotency key" in conflict["error"]
        assert "outcome" not in conflict["metadata"]
    peer.execute.assert_awaited_once()
    assert peer.closed
    restored = await state.refresh_entry(state.registry.get("ac"))
    assert restored["stale"] is False
    assert any(e["event_type"] == "device.restored" for e in state.registry.recent_events)


@pytest.mark.anyio
async def test_cached_wrong_hardware_cannot_receive_write():
    peer = await configured_client()
    peer.hardware_id = "other"
    peer.execute = AsyncMock()
    result = await command(command="set_power", args={"power": False})
    assert result["status"] == "failed"
    assert "outcome" not in result["metadata"]
    peer.execute.assert_not_awaited()


@pytest.mark.anyio
async def test_replay_cannot_confirm_a_different_target_or_value():
    await configured_client()
    payload = {"command": "set_power", "args": {"power": False}, "idempotency_key": uuid4().hex}
    assert (await command(**payload))["status"] == "success"
    assert (await command(**payload))["replayed"] is True
    wrong_target = await command(**payload, device_id="other")
    wrong_value = await command(**{**payload, "args": {"power": True}})
    assert wrong_target["status"] == wrong_value["status"] == "failed"
