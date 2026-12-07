from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

import pytest
from conftest import FakeClient, load_device, load_device_family
from hypothesis import given
from hypothesis import strategies as st
from wled import LightCapability

from piphi_network_wled import state
from piphi_network_wled.schemas import DeviceConfig


@pytest.mark.parametrize("architecture", ["esp8266", "esp32"])
@pytest.mark.parametrize("variant", ["rgb", "cct"])
def test_official_shape_architecture_fixture_families(architecture: str, variant: str) -> None:
    device = load_device_family(architecture, variant=variant)
    assert device.info.architecture == architecture
    assert device.info.name == f"WLED {architecture.upper()} {variant.upper()}"
    assert device.info.mac_address in {"8266aabbccdd", "32aabbccddee"}
    assert device.state.segments
    assert device.effects and device.palettes and device.presets


@pytest.mark.anyio
async def test_topology_add_remove_and_wire_reorder_sequence(fake_client) -> None:
    host = "192.168.1.41"
    device = load_device("rgb")
    FakeClient.devices[host] = device
    await state.apply_config(DeviceConfig(id="topology", host=host, poll_interval_seconds=900))
    entry = state.registry.get("topology")
    try:
        original_ids = list(device.state.segments)
        device.state.segments = dict(reversed(list(device.state.segments.items())))
        await state.refresh_entry(entry, source="wire_reorder")
        assert [item["attributes"].get("segment_id") for item in state.entities_for_entry(entry)[1:]] == [
            0,
            1,
        ]
        assert not [
            item for item in state.registry.recent_events if item["event_type"] == "wled.topology_changed"
        ]

        added = deepcopy(device.state.segments[0])
        device.state.segments[2] = added
        await state.refresh_entry(entry, source="segment_added")
        del device.state.segments[1]
        await state.refresh_entry(entry, source="segment_removed")

        changes = [
            item["payload"]
            for item in state.registry.recent_events
            if item["event_type"] == "wled.topology_changed"
        ]
        assert changes == [{"added": [2], "removed": []}, {"added": [], "removed": [1]}]
        assert original_ids == [0, 1]
        assert entry["segment_ids"] == [0, 2]
    finally:
        await state.remove_config("topology")


@given(st.lists(st.integers(min_value=0, max_value=255), min_size=3, max_size=4))
def test_rgb_rgbw_normalization_property(channels: list[int]) -> None:
    rgb, white = state._normalized_color(channels)
    assert rgb == channels[:3]
    assert white == (channels[3] if len(channels) == 4 else None)
    assert all(type(value) is int and 0 <= value <= 255 for value in rgb)


@given(st.one_of(st.integers(max_value=-1), st.integers(min_value=256), st.booleans(), st.none()))
def test_invalid_color_channel_fails_normalization(value: Any) -> None:
    assert state._normalized_color([0, 1, value]) == (None, None)
    assert state._normalized_byte(value) is None


@given(st.integers(min_value=0, max_value=255))
def test_cct_normalization_property(value: int) -> None:
    assert state._normalized_byte(value) == value


def test_custom_and_missing_capability_metadata_fail_closed() -> None:
    device = load_device("rgb")
    segment = device.state.segments[0]
    segment.light_capabilities = None
    capabilities, commands = state._segment_capabilities(device, 0)
    assert "rgb_color" not in capabilities
    assert "set_color" not in commands

    segment.light_capabilities = LightCapability.RGB_COLOR
    effect = device.effects[int(segment.effect_id)]
    object.__setattr__(effect, "metadata", None)
    capabilities, commands = state._segment_capabilities(device, 0)
    assert "set_color" in commands
    assert not {"set_palette", "set_effect_speed", "set_effect_intensity"} & set(commands)


def test_long_and_ambiguous_catalogs_are_bounded_and_fail_closed() -> None:
    device = load_device("rgb")
    effect = next(iter(device.effects.values()))
    device.effects = {index: deepcopy(effect) for index in range(700)}
    object.__setattr__(device.effects[699], "name", "Tail Effect")
    entry = {
        "config_id": "catalog",
        "device_id": "wled-aabbccddeeff",
        "mac": "aabbccddeeff",
        "host": "192.168.1.42",
        "device": device,
    }
    assert state._resolve_catalog(device.effects, "Tail Effect", "effect") == 699
    assert len(state.diagnostics_for(entry)["effects"]) == state.MAX_CATALOG_ITEMS
    object.__setattr__(device.effects[0], "name", "duplicate")
    object.__setattr__(device.effects[1], "name", "DUPLICATE")
    with pytest.raises(ValueError, match="Unknown effect"):
        state._resolve_catalog(device.effects, "duplicate", "effect")


@pytest.mark.anyio
async def test_websocket_disconnect_reconciles_http_gap(fake_client) -> None:
    host = "192.168.1.43"
    initial = load_device("cct")
    FakeClient.devices[host] = initial
    await state.apply_config(DeviceConfig(id="ws-gap", host=host, poll_interval_seconds=900))
    entry = state.registry.get("ws-gap")
    await state._stop_tasks(entry)

    websocket = deepcopy(initial)
    websocket.state.brightness = 77
    reconciled = deepcopy(initial)
    reconciled.state.brightness = 88

    async def listen(callback) -> None:
        callback(websocket)
        FakeClient.devices[host] = reconciled
        raise OSError("socket closed after a message gap")

    entry["client"].listen = listen
    task = asyncio.create_task(state._websocket_loop(entry))
    try:
        for _ in range(100):
            if entry.get("source") == "websocket_reconcile":
                break
            await asyncio.sleep(0.01)
        assert entry["source"] == "websocket_reconcile"
        assert entry["last_good"]["master"]["brightness"] == 88
        stale = deepcopy(initial)
        stale.state.brightness = 12
        assert (
            state._publish(
                entry,
                stale,
                observed_at=float(entry["observed_at"]) - 1,
                source="late_websocket",
            )
            is False
        )
        assert entry["last_good"]["master"]["brightness"] == 88
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await state.remove_config("ws-gap")


@pytest.mark.anyio
async def test_ambiguous_timeout_is_confirmed_only_by_readback(fake_client, monkeypatch) -> None:
    host = "192.168.1.44"
    FakeClient.devices[host] = load_device("rgb")
    await state.apply_config(DeviceConfig(id="ambiguous", host=host, poll_interval_seconds=900))
    entry = state.registry.get("ambiguous")
    segment_id = "wled-aabbccddeeff-segment-0"
    monkeypatch.setattr(state, "COMMAND_TIMEOUT_SECONDS", 0.01)
    original = entry["client"].segment

    async def applied_then_slow(segment_id: int, **kwargs: Any) -> None:
        await original(segment_id, **kwargs)
        await asyncio.sleep(1)

    entry["client"].segment = applied_then_slow
    try:
        result = await state.execute_command(entry, segment_id, "set_brightness", {"brightness": 73})
        assert result["outcome"] == "confirmed_after_ambiguous_write"
        assert result["state"]["segments"]["0"]["brightness"] == 73

        async def never_applied(_segment_id: int, **_kwargs: Any) -> None:
            await asyncio.sleep(1)

        entry["client"].segment = never_applied
        with pytest.raises(RuntimeError, match="ambiguous"):
            await state.execute_command(entry, segment_id, "set_brightness", {"brightness": 74})
        assert entry["last_good"]["segments"]["0"]["brightness"] == 73
    finally:
        await state.remove_config("ambiguous")


@pytest.mark.anyio
async def test_refresh_publishes_consecutive_observations_in_same_clock_tick(fake_client, monkeypatch) -> None:
    monkeypatch.setattr(state.time, "monotonic", lambda: 100.0)
    host = "192.168.1.49"
    FakeClient.devices[host] = load_device("rgb")
    await state.apply_config(DeviceConfig(id="clock-tick", host=host, poll_interval_seconds=900))
    entry = state.registry.get("clock-tick")
    await state._stop_tasks(entry)
    updated = deepcopy(entry["device"])
    updated.state.brightness = 42
    FakeClient.devices[host] = updated
    try:
        result = await state.refresh_entry(entry, source="read_after_write")
        assert result["master"]["brightness"] == 42
        assert entry["device"] is updated
        assert entry["source"] == "read_after_write"
    finally:
        await state.remove_config("clock-tick")


@pytest.mark.anyio
@pytest.mark.parametrize("ambiguous_write", [False, True])
async def test_cached_matching_state_cannot_confirm_offline_write(fake_client, ambiguous_write) -> None:
    host = "192.168.1.48"
    FakeClient.devices[host] = load_device("rgb")
    await state.apply_config(DeviceConfig(id="cached-readback", host=host, poll_interval_seconds=900))
    entry = state.registry.get("cached-readback")
    await state._stop_tasks(entry)
    cached_power = bool(entry["device"].state.on)
    reads = 0
    writes = 0
    original_update = entry["client"].update

    async def update():
        nonlocal reads
        reads += 1
        return await original_update()

    async def write(**_kwargs: Any) -> None:
        nonlocal writes
        writes += 1
        FakeClient.errors[host] = OSError("device went offline")
        if ambiguous_write:
            raise TimeoutError("write acknowledgement lost")

    entry["client"].update = update
    entry["client"].master = write
    try:
        with pytest.raises(RuntimeError, match="ambiguous" if ambiguous_write else "postcondition"):
            await state.execute_command(
                entry, "wled-aabbccddeeff", "set_power", {"on": cached_power}
            )
        assert reads == state.POSTCONDITION_ATTEMPTS
        assert writes == 1
        assert entry["status"] == "unavailable"
        assert "last_command" not in entry
    finally:
        await state.remove_config("cached-readback")


@pytest.mark.anyio
async def test_missing_read_after_write_postcondition_fails(fake_client) -> None:
    host = "192.168.1.45"
    FakeClient.devices[host] = load_device("rgb")
    await state.apply_config(DeviceConfig(id="postcondition", host=host, poll_interval_seconds=900))
    entry = state.registry.get("postcondition")

    async def ignored(_segment_id: int, **_kwargs: Any) -> None:
        return None

    entry["client"].segment = ignored
    try:
        with pytest.raises(RuntimeError, match="postcondition"):
            await state.execute_command(
                entry,
                "wled-aabbccddeeff-segment-0",
                "set_brightness",
                {"brightness": 91},
            )
    finally:
        await state.remove_config("postcondition")


@pytest.mark.anyio
async def test_offline_restart_keeps_recovery_poll_and_corrupt_state_is_ignored(
    fake_client, tmp_path, monkeypatch
) -> None:
    snapshot = tmp_path / "wled-state.json"
    monkeypatch.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(snapshot))
    host = "192.168.1.46"
    FakeClient.devices[host] = load_device("cct")
    await state.apply_config(DeviceConfig(id="restart", host=host, poll_interval_seconds=900))
    first = state.registry.get("restart")
    await state._stop_tasks(first)
    state.registry.remove("restart")
    state.persisted_state.clear()
    await state.restore_runtime_state()
    FakeClient.errors[host] = OSError("offline")
    await state.apply_config(
        DeviceConfig(id="restart", host=host, poll_interval_seconds=900),
        restored=True,
        allow_unavailable=True,
    )
    restored = state.registry.get("restart")
    try:
        assert isinstance(restored["poll_task"], asyncio.Task)
        assert restored["status"] == "unavailable"
        del FakeClient.errors[host]
        recovered = await state.refresh_entry(restored, source="restart_recovery")
        assert recovered["master"]["connected"] is True
        assert isinstance(restored.get("ws_task"), asyncio.Task)
    finally:
        await state.remove_config("restart")

    snapshot.write_text("{not-json", encoding="utf-8")
    await state.restore_runtime_state()
    assert state.persisted_state == {}


@pytest.mark.anyio
async def test_reconfigure_waits_for_command_and_retires_old_entry(fake_client) -> None:
    host = "192.168.1.47"
    FakeClient.devices[host] = load_device("rgb")
    await state.apply_config(DeviceConfig(id="race", host=host, poll_interval_seconds=900))
    old = state.registry.get("race")
    started = asyncio.Event()
    release = asyncio.Event()
    original = old["client"].segment

    async def blocked(segment_id: int, **kwargs: Any) -> None:
        started.set()
        await release.wait()
        await original(segment_id, **kwargs)

    old["client"].segment = blocked
    command = asyncio.create_task(
        state.execute_command(
            old,
            "wled-aabbccddeeff-segment-0",
            "set_brightness",
            {"brightness": 64},
        )
    )
    await started.wait()
    reconfigure = asyncio.create_task(
        state.apply_config(
            DeviceConfig(id="race", host=host, alias="Reconfigured", poll_interval_seconds=900)
        )
    )
    await asyncio.sleep(0)
    assert not reconfigure.done()
    release.set()
    await command
    await reconfigure
    current = state.registry.get("race")
    try:
        assert current is not old
        assert current["alias"] == "Reconfigured"
        assert old["retired"] is True
        with pytest.raises(RuntimeError, match="configuration changed"):
            await state.execute_command(
                old,
                "wled-aabbccddeeff-segment-0",
                "set_brightness",
                {"brightness": 65},
            )
    finally:
        await state.remove_config("race")
