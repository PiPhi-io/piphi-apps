import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

from piphi_network_tp_link.contract.command.router import _execute_registered_command
from piphi_network_tp_link.contract.config import routes
from piphi_network_tp_link.lib import kasa_client
from piphi_network_tp_link.lib.schemas import TPLinkDeviceConfig
from piphi_network_tp_link.lib.store import registry

MAC = "AA:BB:CC:DD:EE:01"
HOST = "192.168.1.20"
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def plug(monkeypatch):
    entry = registry.set("plug", {
        "config_id": "plug", "device_id": "plug", "host": HOST, "container_id": "test",
        "physical_device_id": "desk-plug", "stale": True, "consecutive_failures": 3,
    })
    registry.update_state("plug", {"is_on": True})
    monkeypatch.setattr(routes, "schedule_event_send", Mock())
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", Mock())
    monkeypatch.setattr(routes, "resolve_local_host", Mock())
    monkeypatch.setattr(routes, "start_device_poll_task", Mock(return_value=None))
    yield entry
    registry.remove("plug")


async def test_missing_switch_never_becomes_off_in_parent_child_or_telemetry(plug, monkeypatch):
    device = SimpleNamespace(
        host=HOST, alias="Desk", model="Meter", mac=MAC, device_type="energy",
        features={"current_power": SimpleNamespace(value=0, unit="W")},
        sys_info={}, children=[SimpleNamespace(), SimpleNamespace(is_on=False)],
    )
    payload = kasa_client._serialize_device(device)
    assert payload.get("is_on") is None
    assert payload["children"][0].get("is_on") is None
    assert payload["children"][1]["is_on"] is False
    assert payload["energy"] == {"current_power_w": 0}
    monkeypatch.setattr(routes, "fetch_device_state", AsyncMock(return_value=payload))
    await routes.trigger_refresh("plug")
    metrics = routes.schedule_telemetry_delivery.call_args.kwargs["metrics"]
    assert metrics["power"] == 0
    assert "is_on" not in metrics and "switch" not in metrics
    assert plug["stale"] is False
    assert [c.kwargs["event_type"] for c in routes.schedule_event_send.call_args_list] == [
        "device.recovered"
    ]


@pytest.mark.parametrize("bad", [
    {}, {"error": "offline"}, {"mac": MAC, "model": "Meter", "signal_strength": -55},
    {"is_on": "false"}, {"energy": {"today_kwh": float("nan")}}, {"current_power_w": False},
    {"features": {"temperature_error": {"value": 1}}},
])
async def test_unusable_refresh_keeps_last_good_and_cannot_recover(plug, monkeypatch, bad):
    snapshot = registry.state_snapshots["plug"]
    monkeypatch.setattr(routes, "fetch_device_state", AsyncMock(return_value=bad))
    with pytest.raises(HTTPException):
        await routes.trigger_refresh("plug")
    assert registry.state_snapshots["plug"] is snapshot
    assert plug["stale"] and plug["consecutive_failures"] == 4
    assert plug["physical_device_id"] == "desk-plug"
    routes.schedule_event_send.assert_not_called()
    routes.schedule_telemetry_delivery.assert_not_called()


@pytest.mark.parametrize("bad_mac", [None, "aa:bb:cc:dd:ee:02"])
async def test_alias_binds_once_and_mac_must_remain_present(plug, monkeypatch, bad_mac):
    monkeypatch.setattr(routes, "fetch_device_state", AsyncMock(side_effect=[
        {"mac": MAC, "is_on": True},
        {"mac": "aa-bb-cc-dd-ee-01", "is_on": False},
        {"mac": bad_mac, "device_id": MAC, "is_on": True},
    ]))
    await routes.trigger_refresh("plug")
    assert plug["physical_device_id"] == MAC
    snapshot = await routes.trigger_refresh("plug")
    assert snapshot["state"]["is_on"] is False
    assert plug["physical_device_id"] == MAC
    with pytest.raises(HTTPException):
        await routes.trigger_refresh("plug")
    assert registry.state_snapshots["plug"] is snapshot
    assert routes.schedule_telemetry_delivery.call_count == 2


@pytest.mark.parametrize("late_error", [False, True])
async def test_late_poll_cannot_undo_manual_recovery(plug, monkeypatch, late_error):
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(**kwargs):
        if started.is_set():
            return {"is_on": False}
        started.set()
        await release.wait()
        if late_error:
            raise TimeoutError
        return {"is_on": True}

    monkeypatch.setattr(routes, "fetch_device_state", fetch)
    async with asyncio.timeout(2):
        task = asyncio.create_task(routes.poll_device_state(
            host=HOST, device_id="plug", container_id="test"
        ))
        try:
            await started.wait()
            snapshot = await routes.trigger_refresh("plug")
            release.set()
            await asyncio.sleep(0)
            assert not task.done()
            assert registry.state_snapshots["plug"] is snapshot
            assert plug["consecutive_failures"] == 0
            assert routes.schedule_telemetry_delivery.call_count == 1
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


@pytest.mark.parametrize("replace", [False, True])
async def test_old_manual_read_cannot_publish_after_config_change(plug, monkeypatch, replace):
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(host, **kwargs):
        if host == HOST:
            started.set()
            await release.wait()
            return {"is_on": True}
        return {"is_on": False}

    monkeypatch.setattr(routes, "fetch_device_state", fetch)
    async with asyncio.timeout(2):
        task = asyncio.create_task(routes.trigger_refresh("plug"))
        await started.wait()
        if replace:
            await routes.apply_device_config(TPLinkDeviceConfig(id="plug", host="192.168.1.21"))
        else:
            await routes.remove_device_config("plug")
        release.set()
        with pytest.raises(HTTPException):
            await task
        if replace:
            assert registry.get("plug")["latest_state"]["is_on"] is False
        else:
            assert "plug" not in registry.state_snapshots
        routes.schedule_telemetry_delivery.assert_not_called()


@pytest.mark.parametrize("later", ["remove", "apply", "refresh"])
async def test_late_config_probe_never_replaces_newer_state(plug, monkeypatch, later):
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(host, **kwargs):
        if host == "192.168.1.21":
            started.set()
            await release.wait()
            return {"is_on": True}
        return {"is_on": False}

    monkeypatch.setattr(routes, "fetch_device_state", fetch)
    async with asyncio.timeout(2):
        task = asyncio.create_task(routes.apply_device_config(
            TPLinkDeviceConfig(id="plug", host="192.168.1.21")
        ))
        await started.wait()
        if later == "remove":
            await routes.remove_device_config("plug")
        elif later == "apply":
            await routes.apply_device_config(TPLinkDeviceConfig(id="plug", host="192.168.1.22"))
        else:
            await routes.trigger_refresh("plug")
        latest = registry.state_snapshots.get("plug")
        release.set()
        with pytest.raises(HTTPException) as error:
            await task
        assert error.value.status_code == 409
        assert registry.state_snapshots.get("plug") is latest
        assert routes.start_device_poll_task.call_count == int(later == "apply")


async def test_reconfigure_fails_before_replacing_bound_device(plug, monkeypatch):
    plug["physical_device_id"] = MAC
    snapshot = registry.state_snapshots["plug"]
    monkeypatch.setattr(routes, "fetch_device_state", AsyncMock(return_value={
        "mac": "AA:BB:CC:DD:EE:02", "is_on": False,
    }))
    with pytest.raises((ValueError, HTTPException)):
        await routes.apply_device_config(TPLinkDeviceConfig(id="plug", host="192.168.1.21"))
    assert registry.get("plug") is plug
    assert registry.state_snapshots["plug"] is snapshot
    routes.start_device_poll_task.assert_not_called()


async def test_error_feature_is_not_an_energy_observation(plug, monkeypatch):
    device = SimpleNamespace(
        host=HOST, alias="Desk", model="Meter", mac=MAC, device_type="energy",
        features={"power_error": SimpleNamespace(value=1)}, sys_info={},
        update=AsyncMock(), disconnect=AsyncMock(),
    )
    monkeypatch.setattr(kasa_client, "_resolve_device", AsyncMock(return_value=device))
    with pytest.raises(HTTPException):
        await routes.trigger_refresh("plug")
    device.update.assert_awaited_once()
    device.disconnect.assert_awaited_once()
    assert plug["stale"] and plug["latest_state"] == {"is_on": True}
    routes.schedule_telemetry_delivery.assert_not_called()


@pytest.mark.parametrize("command", ["refresh", "read_energy"])
@pytest.mark.parametrize("bad", [
    {"mac": MAC, "error": "offline"},
    {"is_on": True, "current_power_w": 1},
    {"mac": "AA:BB:CC:DD:EE:02", "is_on": True, "current_power_w": 1},
])
async def test_read_command_cannot_announce_unverified_observation(plug, monkeypatch, command, bad):
    plug["physical_device_id"] = MAC
    snapshot = registry.state_snapshots["plug"]
    monkeypatch.setattr(routes, "execute_device_command", AsyncMock(return_value=bad))
    monkeypatch.setattr(routes, "fetch_device_state", AsyncMock(return_value=bad))
    request = SimpleNamespace(config_id="plug", command=command, args={})
    result = await _execute_registered_command(request)
    assert not result.ok
    assert [c.kwargs["event_type"] for c in routes.schedule_event_send.call_args_list] == [
        "device.command.failed"
    ]
    assert registry.state_snapshots["plug"] is snapshot
    assert plug["consecutive_failures"] == 4


@pytest.mark.parametrize("command", ["refresh", "read_energy"])
async def test_command_returns_the_single_guarded_read(plug, monkeypatch, command):
    payload = {"mac": MAC, "is_on": False, "current_power_w": 0}
    monkeypatch.setattr(routes, "execute_device_command", AsyncMock(return_value={"is_on": True}))
    monkeypatch.setattr(routes, "fetch_device_state", AsyncMock(return_value=payload))
    request = SimpleNamespace(config_id="plug", command=command, args={})
    result = await _execute_registered_command(request)
    assert result.ok
    assert result.result["result"] == result.result["state"]["state"] == payload
    assert result.result["state"] == registry.state_snapshots["plug"]
    routes.fetch_device_state.assert_awaited_once()
    routes.execute_device_command.assert_not_awaited()
    assert [c.kwargs["event_type"] for c in routes.schedule_event_send.call_args_list] == [
        "device.recovered", "device.turned_off", "device.command.executed"
    ]


async def test_winning_manual_failures_count_once_despite_overlapping_poll(plug, monkeypatch):
    plug.update(stale=False, consecutive_failures=0)
    snapshot = registry.state_snapshots["plug"]
    started, release = asyncio.Event(), asyncio.Event()

    async def offline(**kwargs):
        if not started.is_set():
            started.set()
            await release.wait()
        raise TimeoutError

    monkeypatch.setattr(routes, "fetch_device_state", offline)
    async with asyncio.timeout(2):
        for count in range(1, 5):
            started.clear()
            release.clear()
            poll = asyncio.create_task(routes.poll_device_state(
                host=HOST, device_id="plug", container_id="test"
            ))
            try:
                await started.wait()
                with pytest.raises(HTTPException):
                    await routes.trigger_refresh("plug")
                release.set()
                await asyncio.sleep(0)
                assert plug["consecutive_failures"] == count
                assert plug["stale"] is (count >= 3)
            finally:
                poll.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await poll
    assert registry.state_snapshots["plug"] is snapshot
    assert [c.kwargs["event_type"] for c in routes.schedule_event_send.call_args_list] == [
        "device.stale"
    ]
