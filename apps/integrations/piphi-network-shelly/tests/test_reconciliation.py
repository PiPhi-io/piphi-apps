from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest
from aioshelly.const import NOTIFY_WS_CLOSED

from piphi_network_shelly import state
from piphi_network_shelly.schemas import DeviceConfig
from piphi_network_shelly.shelly_client import ShellySnapshot


@pytest.mark.anyio
async def test_failed_reconnect_cannot_recover_from_queued_or_late_notifications(fake_clients, monkeypatch):
    await state.apply_config(DeviceConfig(id="reject", host="192.168.1.10"))
    session = state.sessions["reject"]
    client = fake_clients[0]
    old_callback = client.callback
    connected = asyncio.Event()
    original = client.connect

    async def reconnect(callback):
        await original(callback)
        client.current.device_info["mac"] = "02000000000B"
        callback("NotifyStatus", {"switch:0": {"output": True}})
        connected.set()

    monkeypatch.setattr(client, "connect", reconnect)
    client.emit(NOTIFY_WS_CLOSED, None)
    client.emit("NotifyStatus", {"switch:0": {"output": True}})
    await asyncio.wait_for(connected.wait(), 3)
    old_callback("NotifyStatus", {"switch:0": {"output": True}})
    client.emit("NotifyEvent", {"events": [{"component": "input:0", "event": "single_push"}]})
    await asyncio.sleep(0.05)
    assert client.closed and session.queue.empty()
    assert not state.registry.state_snapshots["reject"]["state"]["available"]
    assert not any(e["event_type"] in {"shelly.input.event", "shelly.device.recovered"}
                   for e in state.registry.recent_events)


@pytest.mark.anyio
async def test_partial_out_of_order_gapped_notifications_and_backpressure(fake_clients) -> None:
    config = DeviceConfig(id="notify", host="192.168.1.10", allowed_switches=[0])
    await state.apply_config(config)
    session = state.sessions["notify"]
    client = fake_clients[0]

    await session._handle_notification("NotifyStatus", {"seq": 2, "switch:0": {"output": False}})
    assert session.snapshot_data.status["switch:0"]["output"] is False
    await session._handle_notification("NotifyStatus", {"seq": 1, "switch:0": {"output": True}})
    assert session.snapshot_data.status["switch:0"]["output"] is False
    await session._handle_notification("NotifyStatus", {"seq": 5, "switch:0": {"apower": 4.5}})
    assert session.reconcile_requested.is_set()

    for index in range(state.MAX_NOTIFICATION_QUEUE + 20):
        session.notify("NotifyStatus", {"seq": 10 + index, "switch:0": {"apower": index}})
    assert session.queue.qsize() <= state.MAX_NOTIFICATION_QUEUE
    assert session.reconcile_requested.is_set()
    assert client.snapshot_count >= 1


@pytest.mark.anyio
async def test_input_events_dedupe_and_channel_changes_reconcile(fake_clients) -> None:
    await state.apply_config(DeviceConfig(id="events", host="192.168.1.11"))
    session = state.sessions["events"]
    baseline = len(state.registry.recent_events)
    event = {"events": [{"component": "input:0", "event": "single_push", "ts": 1.0}]}
    await session._handle_notification("NotifyEvent", event)
    await session._handle_notification("NotifyEvent", event)
    emitted = [
        item
        for item in state.registry.recent_events[baseline:]
        if item["event_type"] == "shelly.input.event"
    ]
    assert len(emitted) == 1

    status = deepcopy(session.snapshot_data.status)
    status.pop("switch:1")
    fake_clients[0].current = ShellySnapshot(
        session.snapshot_data.device_info,
        session.snapshot_data.config,
        status,
        session.snapshot_data.methods,
    )
    await session.reconcile()
    components = state.registry.state_snapshots["events"]["state"]["components"]
    assert all(component["key"] != "switch:1" for component in components)


@pytest.mark.anyio
async def test_disconnect_stale_reconnect_and_recovery(fake_clients, monkeypatch) -> None:
    monkeypatch.setattr(state, "schedule_event_delivery", lambda **_kwargs: None)
    await state.apply_config(DeviceConfig(id="recover", host="192.168.1.12"))
    session = state.sessions["recover"]
    session._mark_unavailable("test_disconnect")
    stale = state.registry.state_snapshots["recover"]["state"]
    assert stale["available"] is False and stale["stale"] is True
    await session.reconcile()
    recovered = state.registry.state_snapshots["recover"]["state"]
    assert recovered["available"] is True and recovered["stale"] is False
    event_types = [event["event_type"] for event in state.registry.recent_events]
    assert "shelly.device.unavailable" in event_types
    assert "shelly.device.recovered" in event_types


@pytest.mark.anyio
async def test_dhcp_move_preserves_mac_but_rejects_identity_change(fake_clients, monkeypatch) -> None:
    await state.apply_config(DeviceConfig(id="dhcp", host="192.168.1.13"))
    await state.apply_config(DeviceConfig(id="dhcp", host="192.168.1.99"))
    assert len(fake_clients) == 2
    changed = deepcopy(fake_clients[-1].current)
    info = {**changed.device_info, "mac": "001122334455"}
    changed = ShellySnapshot(info, changed.config, changed.status, changed.methods)
    client_type = type(fake_clients[-1])
    monkeypatch.setattr(state, "client_factory", lambda config: client_type(config, changed))
    with pytest.raises(Exception, match="physical device"):
        await state.apply_config(DeviceConfig(id="dhcp", host="192.168.1.100"))
