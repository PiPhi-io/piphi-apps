from __future__ import annotations

import asyncio
import json

import pytest
from conftest import FakeClient, load_device
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError
from wled.models import EffectMetadata

from piphi_network_wled import state
from piphi_network_wled.privacy import redact
from piphi_network_wled.schemas import DeviceConfig
from piphi_network_wled.wled_client import SafeWLEDClient, local_endpoint


async def configure(host: str = "192.168.1.20", fixture: str = "rgb") -> dict:
    FakeClient.devices[host] = load_device(fixture)
    await state.apply_config(DeviceConfig(id="test", host=host, poll_interval_seconds=900))
    return state.registry.get("test")


async def cleanup() -> None:
    if state.registry.get("test") is not None:
        await state.remove_config("test")


@pytest.mark.anyio
async def test_dynamic_topology_and_precise_segment_gating(fake_client) -> None:
    entry = await configure(fixture="rgb")
    try:
        entities = state.entities_for_entry(entry)
        assert [item["id"] for item in entities] == [
            "wled-aabbccddeeff",
            "wled-aabbccddeeff-segment-0",
            "wled-aabbccddeeff-segment-1",
        ]
        assert "set_color" in entities[1]["capabilities"]
        assert "white_channel" not in entities[1]["capabilities"]

        changed = load_device("rgb")
        del changed.state.segments[1]
        FakeClient.devices[entry["host"]] = changed
        await state.refresh_entry(entry)
        assert len(state.entities_for_entry(entry)) == 2
        assert [event["event_type"] for event in state.registry.recent_events].count(
            "wled.topology_changed"
        ) == 1
    finally:
        await cleanup()


@pytest.mark.anyio
async def test_cct_rgbw_gating_and_missing_effect_metadata(fake_client) -> None:
    entry = await configure(fixture="cct")
    try:
        segment = state.entities_for_entry(entry)[1]
        assert {"rgb_color", "white_channel", "color_temperature"} <= set(segment["capabilities"])
        device = entry["device"]
        current = device.effects[int(device.state.segments[0].effect_id)]
        object.__setattr__(current, "metadata", None)
        capabilities = state.entities_for_entry(entry)[1]["capabilities"]
        assert "set_palette" not in capabilities
        assert "set_effect_speed" not in capabilities
    finally:
        await cleanup()


@pytest.mark.anyio
async def test_command_allow_lists_coalescing_and_read_after_write(fake_client) -> None:
    entry = await configure()
    entity = "wled-aabbccddeeff-segment-0"
    try:
        first, second = await asyncio.gather(
            state.execute_command(entry, entity, "set_brightness", {"brightness": 42}),
            state.execute_command(entry, entity, "set_brightness", {"brightness": 42}),
        )
        assert first["state"]["segments"]["0"]["brightness"] == 42
        assert second == first
        assert len([call for call in entry["client"].calls if call[0] == "segment"]) == 1
        with pytest.raises(ValueError, match="Unknown effect"):
            await state.execute_command(entry, entity, "set_effect", {"effect": "not-on-device"})
        with pytest.raises(ValueError, match="0 to 255"):
            await state.execute_command(entry, entity, "set_brightness", {"brightness": 256})
    finally:
        await cleanup()


@pytest.mark.anyio
async def test_dhcp_identity_mismatch_rolls_back(fake_client) -> None:
    entry = await configure()
    try:
        replacement = load_device()
        replacement.info.mac_address = "112233445566"
        FakeClient.devices["192.168.1.21"] = replacement
        with pytest.raises(ValueError, match="identity"):
            await state.apply_config(DeviceConfig(id="test", host="192.168.1.21"))
        assert state.registry.get("test")["host"] == entry["host"]
    finally:
        await cleanup()


@pytest.mark.anyio
async def test_stale_recovery_and_transition_deduplication(fake_client) -> None:
    entry = await configure()
    try:
        FakeClient.errors[entry["host"]] = OSError("offline secret")
        first = await state.refresh_entry(entry)
        second = await state.refresh_entry(entry)
        assert first["stale"] is True and second["consecutive_failures"] == 2
        del FakeClient.errors[entry["host"]]
        recovered = await state.refresh_entry(entry)
        assert recovered["master"]["connected"] is True
        events = [item["event_type"] for item in state.registry.recent_events]
        assert events.count("wled.unavailable") == 1
        assert events.count("wled.recovered") == 1
    finally:
        await cleanup()


def test_out_of_order_snapshot_is_ignored() -> None:
    device = load_device()
    entry = {"mac": "aabbccddeeff", "observed_at": 20.0, "config_id": "x", "device_id": "wled-aabbccddeeff"}
    assert state._publish(entry, device, observed_at=19.0, source="websocket") is False
    assert entry["observed_at"] == 20.0


def test_huge_catalog_diagnostics_are_bounded() -> None:
    device = load_device()
    effect = next(iter(device.effects.values()))
    device.effects = {index: effect for index in range(2000)}
    entry = {
        "config_id": "x",
        "device_id": "wled-aabbccddeeff",
        "mac": "aabbccddeeff",
        "host": "192.168.1.2",
        "device": device,
    }
    assert len(state.diagnostics_for(entry)["effects"]) == state.MAX_CATALOG_ITEMS


@pytest.mark.anyio
async def test_private_dns_policy_rejects_rebinding() -> None:
    async def public(_host: str) -> set[str]:
        return {"192.168.1.2", "8.8.8.8"}

    with pytest.raises(ValueError, match="outside"):
        await SafeWLEDClient("lamp.local", resolver=public).update()


@given(
    st.sampled_from(
        [
            "http://192.168.1.2",
            "127.0.0.1",
            "8.8.8.8",
            "169.254.169.254",
            "lamp.example",
            "user@lamp.local",
            "lamp.local:81",
        ]
    )
)
def test_ssrf_policy_fails_closed(value: str) -> None:
    with pytest.raises(ValueError):
        local_endpoint(value)


def test_config_rejects_secrets_and_redaction_is_recursive() -> None:
    with pytest.raises(ValidationError):
        DeviceConfig(id="x", host="192.168.1.2", api_key="secret")
    clean = redact({"nested": [{"authorization": "canary"}], "wifi": {"bssid": "canary"}, "ok": True})
    assert "canary" not in json.dumps(clean)


@pytest.mark.anyio
async def test_restart_restores_last_good_while_offline(fake_client, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(tmp_path / "state.json"))
    entry = await configure()
    await state._stop_tasks(entry)
    state.registry.remove("test")
    state.persisted_state.clear()
    await state.restore_runtime_state()
    FakeClient.errors[entry["host"]] = OSError("offline")
    await state.apply_config(
        DeviceConfig(id="test", host=entry["host"]), restored=True, allow_unavailable=True
    )
    try:
        restored = state.registry.get("test")
        assert restored["mac"] == "aabbccddeeff"
        assert restored["last_good"]["master"]["connected"] is True
        assert restored["status"] == "unavailable"
    finally:
        await cleanup()


@pytest.mark.anyio
async def test_tasks_are_bounded_and_unload_disconnects(fake_client) -> None:
    entry = await configure()
    client = entry["client"]
    assert sum(isinstance(entry.get(key), asyncio.Task) for key in ("poll_task", "ws_task")) <= 2
    await cleanup()
    assert client.connected is False


@pytest.mark.anyio
async def test_all_typed_command_paths_and_color_boundaries(fake_client) -> None:
    entry = await configure(fixture="cct")
    master = "wled-aabbccddeeff"
    segment = f"{master}-segment-0"
    device = entry["device"]
    current_effect = device.effects[int(device.state.segments[0].effect_id)]
    object.__setattr__(current_effect, "metadata", EffectMetadata._deserialize("!,!;!;!;1"))
    try:
        await state.execute_command(entry, master, "set_power", {"on": False})
        await state.execute_command(entry, master, "set_brightness", {"brightness": 100})
        assert device.presets
        preset_id = next(iter(device.presets))
        await state.execute_command(entry, master, "activate_preset", {"preset": preset_id})
        await state.execute_command(entry, segment, "set_color", {"rgb": [1, 2, 3]})
        await state.execute_command(entry, segment, "set_color", {"rgbw": [1, 2, 3, 4]})
        await state.execute_command(entry, segment, "set_color", {"cct": 127})
        effect_id = next(iter(device.effects))
        palette_id = next(iter(device.palettes))
        await state.execute_command(entry, segment, "set_effect", {"effect": effect_id})
        object.__setattr__(device.effects[effect_id], "metadata", EffectMetadata._deserialize("!,!;!;!;1"))
        await state.execute_command(entry, segment, "set_palette", {"palette": palette_id})
        await state.execute_command(entry, segment, "set_effect_speed", {"speed": 99})
        await state.execute_command(entry, segment, "set_effect_intensity", {"intensity": 88})
        assert device.state.segments[0].speed == 99
        assert device.state.segments[0].intensity == 88
        with pytest.raises(ValueError, match="three or four"):
            await state.execute_command(entry, segment, "set_color", {"rgb": [1, 2]})
        with pytest.raises(ValueError, match="not available"):
            await state.execute_command(entry, master, "set_color", {"rgb": [1, 2, 3]})
    finally:
        await cleanup()


@pytest.mark.anyio
async def test_safe_client_pins_private_resolution_and_forwards_calls() -> None:
    class Upstream:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def update(self):
            self.calls.append("update")
            return load_device()

        async def connect(self) -> None:
            self.calls.append("connect")

        async def listen(self, callback) -> None:
            self.calls.append("listen")

        async def disconnect(self) -> None:
            self.calls.append("disconnect")

        async def master(self, **kwargs) -> None:
            self.calls.append("master")

        async def segment(self, **kwargs) -> None:
            self.calls.append("segment")

        async def preset(self, preset) -> None:
            self.calls.append("preset")

    async def private(_host: str) -> set[str]:
        return {"192.168.1.9"}

    upstream = Upstream()
    client = SafeWLEDClient("lamp.local", resolver=private)
    client.client = upstream  # type: ignore[assignment]
    client.resolved_address = "192.168.1.9"
    assert (await client.update()).info.mac_address == "aabbccddeeff"
    await client.connect()
    await client.listen(lambda _device: None)
    await client.master(on=True)
    await client.segment(0, on=True)
    await client.preset(1)
    await client.disconnect()
    assert upstream.calls == ["update", "connect", "listen", "master", "segment", "preset", "disconnect"]


def test_runtime_port_validation(monkeypatch) -> None:
    from piphi_network_wled.settings import DEFAULT_PORT, runtime_port

    monkeypatch.delenv("PORT", raising=False)
    assert runtime_port() == DEFAULT_PORT
    for value in ("invalid", "0", "65536"):
        monkeypatch.setenv("PORT", value)
        with pytest.raises(ValueError, match="1 and 65535"):
            runtime_port()
