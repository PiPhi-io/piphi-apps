from __future__ import annotations

import asyncio
import json
import struct
from pathlib import Path

import httpx
import pytest

from piphi_network_huawei_solar import state
from piphi_network_huawei_solar.main import app
from piphi_network_huawei_solar.schemas import DeviceConfig
from piphi_network_huawei_solar.sun2000 import (
    InverterReading,
    local_endpoint,
    read_sun2000,
)


class FakeWriter:
    def __init__(self) -> None:
        self.requests = b""
        self.closed = False

    def write(self, data: bytes) -> None:
        self.requests += data

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        return None


@pytest.mark.anyio
async def test_reads_documented_registers_and_scales_energy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(
        struct.pack(">HHHB", 1, 0, 7, 1)
        + bytes([3, 4])
        + struct.pack(">i", -1200)
        + struct.pack(">HHHB", 2, 0, 7, 1)
        + bytes([3, 4])
        + struct.pack(">I", 1456)
    )
    reader.feed_eof()
    writer = FakeWriter()

    async def connect(host: str, port: int):
        assert (host, port) == ("127.0.0.1", 1502)
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", connect)
    reading = await read_sun2000("127.0.0.1:1502")
    assert reading == InverterReading(active_power_w=-1200, daily_yield_kwh=14.56)
    assert writer.requests == (
        struct.pack(">HHHBBHH", 1, 0, 6, 1, 3, 32080, 2)
        + struct.pack(">HHHBBHH", 2, 0, 6, 1, 3, 32114, 2)
    )
    assert writer.closed


@pytest.mark.anyio
async def test_exception_response_is_not_a_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(struct.pack(">HHHB", 1, 0, 3, 1) + bytes([0x83, 2]))
    reader.feed_eof()
    writer = FakeWriter()

    async def connect(_host: str, _port: int):
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", connect)
    with pytest.raises(ValueError, match="rejected"):
        await read_sun2000("127.0.0.1")
    assert writer.closed


@pytest.mark.parametrize("host", ["example.com", "8.8.8.8", "127.0.0.1/path", "user@127.0.0.1"])
def test_nonlocal_or_ambiguous_hosts_rejected(host: str) -> None:
    with pytest.raises(ValueError):
        local_endpoint(host)


@pytest.mark.anyio
async def test_out_of_range_unit_never_connects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_connect(*_args):
        raise AssertionError("must not connect")

    monkeypatch.setattr(asyncio, "open_connection", no_connect)
    with pytest.raises(ValueError, match="unit ID"):
        await read_sun2000("127.0.0.1", 248)


@pytest.mark.anyio
async def test_dns_rebinding_to_public_address_never_connects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()

    async def public_result(*_args, **_kwargs):
        return [(2, 1, 6, "", ("8.8.8.8", 502))]

    async def no_connect(*_args, **_kwargs):
        raise AssertionError("public destination must not be contacted")

    monkeypatch.setattr(loop, "getaddrinfo", public_result)
    monkeypatch.setattr(asyncio, "open_connection", no_connect)
    with pytest.raises(ValueError, match="outside the local network"):
        await read_sun2000("inverter.local")


@pytest.mark.anyio
async def test_runtime_publishes_actual_reading_and_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = state.make_entry(DeviceConfig(id="huawei-test", host="127.0.0.1", unit_id=0))
    state.registry.set(entry["config_id"], entry)
    calls: list[tuple[str, int]] = []

    async def successful_read(host: str, unit_id: int) -> InverterReading:
        calls.append((host, unit_id))
        return InverterReading(active_power_w=2040, daily_yield_kwh=8.5)

    monkeypatch.setattr(state, "read_sun2000", successful_read)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)
    try:
        metrics = await state.refresh_entry(entry)
        assert metrics["connected"] is True
        assert metrics["available"] is True
        assert metrics["stale"] is False
        assert metrics["active_power_w"] == 2040
        assert metrics["daily_yield_kwh"] == 8.5
        assert calls == [("127.0.0.1:502", 0)]

        async def failed_read(_host: str, _unit_id: int) -> InverterReading:
            raise TimeoutError

        monkeypatch.setattr(state, "read_sun2000", failed_read)
        failed = await state.refresh_entry(entry)
        assert failed["connected"] is False
        assert failed["available"] is False
        assert failed["stale"] is True
        assert failed["active_power_w"] == 2040
        assert failed["reason"] == "inverter_read_failed"
        assert failed["consecutive_failures"] == 1
    finally:
        state.registry.remove(entry["config_id"])


@pytest.mark.anyio
async def test_refreshes_are_serialized_and_recovery_transition_is_deduplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = state.make_entry(DeviceConfig(id="serialized", host="127.0.0.1"))
    state.registry.set(entry["config_id"], entry)
    event_offset = len(state.registry.recent_events)
    active = 0
    maximum = 0
    outcomes = iter(
        [InverterReading(1, 2.0), TimeoutError(), TimeoutError(), InverterReading(3, 4.0)]
    )

    async def fake_read(_host: str, _unit_id: int) -> InverterReading:
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        active -= 1
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(state, "read_sun2000", fake_read)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)
    try:
        await state.refresh_entry(entry)
        await asyncio.gather(state.refresh_entry(entry), state.refresh_entry(entry))
        recovered = await state.refresh_entry(entry)
        assert maximum == 1
        assert recovered["active_power_w"] == 3
        event_types = [event["event_type"] for event in state.registry.recent_events[event_offset:]]
        assert event_types.count("inverter.unavailable") == 1
        assert event_types.count("inverter.recovered") == 1
    finally:
        await state.remove_config(entry["config_id"])


@pytest.mark.anyio
async def test_unconfigured_runtime_has_no_demo_entity() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        entities = (await client.get("/entities")).json()["entities"]
        assert all(entity["id"] != "demo-device" for entity in entities)
        discovery = (await client.post("/discover", json={})).json()
        assert not discovery.get("devices")


def test_widget_consumes_only_read_only_metrics() -> None:
    root = Path(__file__).parents[1]
    package = json.loads((root / "experiences/production/package.source.json").read_text())
    widget = package["widgets"][0]
    assert widget["runtime"] == "declarative"
    assert {slot["capability_requirements"][0] for slot in widget["binding_slots"]} == {
        "active_power_w",
        "daily_yield_kwh",
    }
    assert all(slot["binding_modes"] == ["read"] for slot in widget["binding_slots"])


@pytest.mark.anyio
@pytest.mark.parametrize("replacement", [False, True])
@pytest.mark.parametrize("failed", [False, True])
async def test_retired_poll_cannot_restore_state_or_publish_telemetry(
    monkeypatch: pytest.MonkeyPatch, replacement: bool, failed: bool
) -> None:
    config = DeviceConfig(id="retired-poll", host="127.0.0.1")
    entry = state.make_entry(config)
    state.registry.set(entry["config_id"], entry)
    started = asyncio.Event()
    finish = asyncio.Event()
    deliveries = []

    async def blocked_read(_host: str, _unit_id: int) -> InverterReading:
        started.set()
        await finish.wait()
        if failed:
            raise TimeoutError
        return InverterReading(123, 4.5)

    monkeypatch.setattr(state, "read_sun2000", blocked_read)
    monkeypatch.setattr(
        state, "schedule_telemetry_delivery", lambda **kwargs: deliveries.append(kwargs)
    )
    poll = asyncio.create_task(state.refresh_entry(entry))
    try:
        await started.wait()
        await state.remove_config(entry["config_id"])
        if replacement:
            current = state.make_entry(config.model_copy(update={"unit_id": 2}))
            state.registry.set(entry["config_id"], current)
            state.registry.update_state(entry["config_id"], {"connected": False, "stale": True})
        finish.set()
        result = await poll
        assert result["connected"] is False
        assert deliveries == []
        if replacement:
            assert state.registry.get(entry["config_id"]) is current
            assert current["latest_state"] == {"connected": False, "stale": True}
        else:
            assert entry["config_id"] not in state.registry.state_snapshots
    finally:
        finish.set()
        await poll
        await state.remove_config(entry["config_id"])


@pytest.mark.parametrize("unit_id", [True, False, 1.0, "1"])
def test_unit_id_is_not_silently_coerced(unit_id) -> None:
    with pytest.raises(ValueError):
        DeviceConfig(id="unit-validation", host="127.0.0.1", unit_id=unit_id)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "response",
    [
        struct.pack(">HHHB", 99, 0, 7, 1) + bytes([3, 4, 0, 0, 0, 1]),
        struct.pack(">HHHB", 1, 0, 7, 2) + bytes([3, 4, 0, 0, 0, 1]),
        struct.pack(">HHHB", 1, 0, 7, 1) + bytes([3, 2, 0, 0, 0, 1]),
        struct.pack(">HHHB", 1, 0, 7, 1) + bytes([3, 4]),
    ],
)
async def test_malformed_or_truncated_response_closes_connection(monkeypatch, response) -> None:
    reader = asyncio.StreamReader()
    reader.feed_data(response)
    reader.feed_eof()
    writer = FakeWriter()

    async def connect(_host, _port):
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", connect)
    with pytest.raises((ValueError, EOFError)):
        await read_sun2000("127.0.0.1")
    assert writer.closed


@pytest.mark.anyio
async def test_cancelled_poll_closes_connection(monkeypatch) -> None:
    writer = FakeWriter()
    connected = asyncio.Event()

    async def connect(_host, _port):
        connected.set()
        return asyncio.StreamReader(), writer

    monkeypatch.setattr(asyncio, "open_connection", connect)
    task = asyncio.create_task(read_sun2000("127.0.0.1"))
    await connected.wait()
    # Allow open_connection's wait_for to hand ownership to the reader.
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert writer.closed
