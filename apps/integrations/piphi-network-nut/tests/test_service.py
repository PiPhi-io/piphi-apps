from __future__ import annotations
import asyncio

from pathlib import Path
from types import SimpleNamespace

import pytest

from piphi_network_nut.persistence import StateStore
from piphi_network_nut.protocol import NUTServerSnapshot
from piphi_network_nut.schemas import DeviceConfig
from piphi_network_nut.service import NUTRuntimeService
from private_assertions import assert_private_state


class Registry:
    def __init__(self) -> None:
        self.entries = {}
        self.states = {}
        self.events = []
    def set(self, config_id, entry): self.entries[config_id] = entry
    def get(self, config_id): return self.entries.get(config_id)
    def remove(self, config_id): return self.entries.pop(config_id, None)
    def update_state(self, config_id, state, *, device_id): self.states[config_id] = {"state": state, "device_id": device_id}
    def append_event(self, event): self.events.append(event)


class Client:
    def __init__(self, snapshots): self.snapshots, self.index, self.closed = snapshots, 0, False
    async def read(self):
        value = self.snapshots[min(self.index, len(self.snapshots) - 1)]
        self.index += 1
        if isinstance(value, Exception): raise value
        return value
    async def close(self): self.closed = True


class Clock:
    def __init__(self) -> None: self.value = 0.0
    def __call__(self) -> float: return self.value
    def advance(self, seconds: float) -> None: self.value += seconds


def snapshot(status: str, *, charge: str = "90") -> NUTServerSnapshot:
    return NUTServerSnapshot({"ups1": "Primary", "ups2": "Secondary"}, {
        "ups1": {"ups.status": status, "battery.charge": charge, "battery.runtime": "600", "ups.load": "20", "input.voltage": "120", "output.voltage": "119"},
        "ups2": {"ups.status": "OL", "battery.charge": "bad"},
    }, True)


@pytest.mark.asyncio
async def test_multi_ups_baseline_dedupe_stale_recovery_and_restart(monkeypatch, tmp_path: Path) -> None:
    telemetry, events = [], []
    monkeypatch.setattr("piphi_network_nut.service.schedule_telemetry_delivery", lambda **kwargs: telemetry.append(kwargs))
    monkeypatch.setattr("piphi_network_nut.service.schedule_event_delivery", lambda **kwargs: events.append(kwargs))
    registry = Registry()
    runtime = SimpleNamespace(process_state=object(), auth=object())
    store = StateStore(str(tmp_path / "private" / "state.json"))
    client = Client([snapshot("OL"), snapshot("OB"), snapshot("OB"), OSError("disconnect"), snapshot("OL LB")])
    clock = Clock()
    service = NUTRuntimeService(registry=registry, runtime=runtime, telemetry=object(), event_client=object(), record_event=registry.append_event, client_factory=lambda _config: client, store=store, monotonic=clock)
    config = DeviceConfig(id="server", config_id="server", device_id="server", container_id="container", host="upsd.lan")
    entry = {"config_id": "server", "device_id": "server", "container_id": "container"}
    await service.configure(config, entry)
    assert len(entry["devices"]) == 2 and not events
    await service.refresh("server")
    assert [event["event_type"] for event in events] == ["ups.on_battery"]
    await service.refresh("server")
    assert len(events) == 1
    clock.advance(121)
    with pytest.raises(OSError): await service.refresh("server")
    assert registry.states["server"]["state"]["stale"] is True
    assert registry.states["server"]["state"]["upses"]["ups1"]["battery_charge_percent"] == 90
    await service.refresh("server")
    assert [event["event_type"] for event in events] == ["ups.on_battery", "ups.utility_restored", "ups.low_battery"]
    assert service.poll_status["server"]["failure_count"] == 0
    await service.close()
    assert client.closed

    # Persisted baseline suppresses a startup storm and still recognizes the next transition.
    events.clear()
    restarted_client = Client([snapshot("OL LB"), snapshot("OL")])
    restarted = NUTRuntimeService(registry=registry, runtime=runtime, telemetry=object(), event_client=object(), record_event=registry.append_event, client_factory=lambda _config: restarted_client, store=store)
    await restarted.configure(config, entry)
    assert events == []
    await restarted.refresh("server")
    assert [event["event_type"] for event in events] == ["ups.low_battery_cleared"]
    await restarted.close()


def test_retry_is_exponentially_bounded() -> None:
    interval = 30
    delays = [min(interval * (2 ** min(failures, 4)), 300) for failures in range(20)]
    assert delays[:5] == [30, 60, 120, 240, 300]
    assert max(delays) == 300


@pytest.mark.asyncio
async def test_stale_threshold_disconnect_storm_and_recovery(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("piphi_network_nut.service.schedule_telemetry_delivery", lambda **_kwargs: None)
    monkeypatch.setattr("piphi_network_nut.service.schedule_event_delivery", lambda **_kwargs: None)
    clock = Clock()
    client = Client([snapshot("OL"), OSError("one"), OSError("two"), OSError("three"), snapshot("OL")])
    registry = Registry()
    service = NUTRuntimeService(
        registry=registry,
        runtime=SimpleNamespace(process_state=object(), auth=object()),
        telemetry=object(), event_client=object(), record_event=registry.append_event,
        client_factory=lambda _config: client, store=StateStore(str(tmp_path / "private" / "state.json")), monotonic=clock,
    )
    config = DeviceConfig(id="server", config_id="server", device_id="server", host="upsd.lan", stale_after_seconds=30)
    entry = {"config_id": "server", "device_id": "server"}
    await service.configure(config, entry)
    last_good = service._active["server"].last_good["ups1"].copy()
    clock.advance(10)
    with pytest.raises(OSError): await service.refresh("server")
    assert registry.states["server"]["state"]["available"] is True
    assert registry.states["server"]["state"]["stale"] is False
    disconnected = registry.states["server"]["state"]["upses"]["ups1"]
    assert disconnected["connected"] is False
    assert disconnected["available"] is True and disconnected["stale"] is False
    clock.advance(21)
    for _ in range(2):
        with pytest.raises(OSError): await service.refresh("server")
    assert registry.states["server"]["state"]["available"] is False
    assert registry.states["server"]["state"]["stale"] is True
    stale_ups = registry.states["server"]["state"]["upses"]["ups1"]
    assert stale_ups["connected"] is False
    assert stale_ups["available"] is False and stale_ups["stale"] is True
    assert stale_ups["freshness_timestamp"] == last_good["freshness_timestamp"]
    assert stale_ups["battery_charge_percent"] == last_good["battery_charge_percent"]
    assert entry["devices"][0]["state"] == stale_ups
    assert service._active["server"].last_good["ups1"] == last_good
    recovered = await service.refresh("server")
    assert recovered["connected"] is True and recovered["stale"] is False
    assert recovered["upses"]["ups1"]["connected"] is True
    assert recovered["upses"]["ups1"]["available"] is True
    assert recovered["upses"]["ups1"]["stale"] is False
    assert entry["devices"][0]["state"] == recovered["upses"]["ups1"]
    assert service.poll_status["server"]["failure_count"] == 0
    await service.close()


@pytest.mark.asyncio
async def test_multi_ups_add_remove_churn_purges_ghost_state_and_transition_baseline(monkeypatch, tmp_path: Path) -> None:
    events = []
    monkeypatch.setattr("piphi_network_nut.service.schedule_telemetry_delivery", lambda **_kwargs: None)
    monkeypatch.setattr("piphi_network_nut.service.schedule_event_delivery", lambda **kwargs: events.append(kwargs))
    first = NUTServerSnapshot({"a": "A", "b": "B"}, {"a": {"ups.status": "OL"}, "b": {"ups.status": "OL"}}, True)
    removed = NUTServerSnapshot({"a": "A"}, {"a": {"ups.status": "OL"}}, True)
    readded = NUTServerSnapshot({"a": "A", "b": "B"}, {"a": {"ups.status": "OL"}, "b": {"ups.status": "OB"}}, True)
    client = Client([first, removed, OSError("offline"), readded])
    registry = Registry()
    service = NUTRuntimeService(
        registry=registry, runtime=SimpleNamespace(process_state=object(), auth=object()), telemetry=object(),
        event_client=object(), record_event=registry.append_event, client_factory=lambda _config: client,
        store=StateStore(str(tmp_path / "private" / "state.json")),
    )
    config = DeviceConfig(id="server", config_id="server", device_id="server", host="upsd.lan")
    entry = {"config_id": "server", "device_id": "server"}
    await service.configure(config, entry)
    await service.refresh("server")
    assert set(service._active["server"].last_good) == {"a"}
    assert set(service._active["server"].baseline) == {"a"}
    with pytest.raises(OSError): await service.refresh("server")
    assert set(registry.states["server"]["state"]["upses"]) == {"a"}
    await service.refresh("server")
    assert events == []  # A reappearing UPS establishes a new baseline instead of emitting a storm.
    assert set(registry.states["server"]["state"]["upses"]) == {"a", "b"}
    await service.close()


@pytest.mark.asyncio
async def test_failed_reconfigure_preserves_old_runtime_and_registry(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("piphi_network_nut.service.schedule_telemetry_delivery", lambda **_kwargs: None)
    old_client = Client([snapshot("OL")])
    failed_client = Client([OSError("candidate unavailable")])
    clients = iter([old_client, failed_client])
    registry = Registry()
    service = NUTRuntimeService(
        registry=registry, runtime=SimpleNamespace(process_state=object(), auth=object()), telemetry=object(),
        event_client=object(), record_event=registry.append_event, client_factory=lambda _config: next(clients),
        store=StateStore(str(tmp_path / "private" / "state.json")),
    )
    old_config = DeviceConfig(id="server", config_id="server", device_id="server", host="old-ups.lan")
    old_entry = {"config_id": "server", "device_id": "server", "host": "old-ups.lan"}
    await service.configure(old_config, old_entry)
    new_config = old_config.model_copy(update={"host": "new-ups.lan"})
    with pytest.raises(OSError):
        await service.configure(new_config, {**old_entry, "host": "new-ups.lan"})
    assert service._active["server"].client is old_client
    assert registry.get("server")["host"] == "old-ups.lan"
    assert old_client.closed is False and failed_client.closed is True
    await service.close()


@pytest.mark.asyncio
async def test_same_config_reconfigure_race_is_serialized_in_request_order(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("piphi_network_nut.service.schedule_telemetry_delivery", lambda **_kwargs: None)
    started, release = asyncio.Event(), asyncio.Event()

    class GatedClient(Client):
        async def read(self):
            started.set()
            await release.wait()
            return await super().read()

    initial, first, second = Client([snapshot("OL")]), GatedClient([snapshot("OL")]), Client([snapshot("OL")])
    clients = iter([initial, first, second])
    registry = Registry()
    service = NUTRuntimeService(
        registry=registry, runtime=SimpleNamespace(process_state=object(), auth=object()), telemetry=object(),
        event_client=object(), record_event=registry.append_event, client_factory=lambda _config: next(clients),
        store=StateStore(str(tmp_path / "private" / "state.json")),
    )
    base = DeviceConfig(id="server", config_id="server", device_id="server", host="initial.lan")
    await service.configure(base, {"config_id": "server", "device_id": "server", "host": "initial.lan"})
    task_one = asyncio.create_task(service.configure(base.model_copy(update={"host": "first.lan"}), {"config_id": "server", "device_id": "server", "host": "first.lan"}))
    await started.wait()
    task_two = asyncio.create_task(service.configure(base.model_copy(update={"host": "second.lan"}), {"config_id": "server", "device_id": "server", "host": "second.lan"}))
    await asyncio.sleep(0)
    assert registry.get("server")["host"] == "initial.lan"
    release.set()
    await asyncio.gather(task_one, task_two)
    assert service._active["server"].config.host == "second.lan"
    assert registry.get("server")["host"] == "second.lan"
    assert initial.closed is True and first.closed is True and second.closed is False
    await service.close()


@pytest.mark.asyncio
async def test_deconfigure_waits_for_inflight_reconfigure_and_cannot_be_resurrected(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("piphi_network_nut.service.schedule_telemetry_delivery", lambda **_kwargs: None)
    started, release = asyncio.Event(), asyncio.Event()

    class GatedClient(Client):
        async def read(self):
            started.set()
            await release.wait()
            return await super().read()

    initial, replacement = Client([snapshot("OL")]), GatedClient([snapshot("OL")])
    clients = iter([initial, replacement])
    registry = Registry()
    service = NUTRuntimeService(
        registry=registry, runtime=SimpleNamespace(process_state=object(), auth=object()), telemetry=object(),
        event_client=object(), record_event=registry.append_event, client_factory=lambda _config: next(clients),
        store=StateStore(str(tmp_path / "private" / "state.json")),
    )
    config = DeviceConfig(id="server", config_id="server", device_id="server", host="initial.lan")
    await service.configure(config, {"config_id": "server", "device_id": "server"})
    reconfigure = asyncio.create_task(service.configure(config.model_copy(update={"host": "replacement.lan"}), {"config_id": "server", "device_id": "server"}))
    await started.wait()
    deconfigure = asyncio.create_task(service.remove("server"))
    await asyncio.sleep(0)
    assert not deconfigure.done()
    release.set()
    await reconfigure
    assert await deconfigure is True
    assert "server" not in service._active
    assert replacement.closed is True


@pytest.mark.asyncio
async def test_corrupt_persistence_recovers_atomically_and_deconfigure_removes_state(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("piphi_network_nut.service.schedule_telemetry_delivery", lambda **_kwargs: None)
    state_path = tmp_path / "private" / "state.json"
    StateStore(str(state_path)).save({})
    state_path.write_bytes(b"\xffnot-json")
    registry = Registry()
    service = NUTRuntimeService(
        registry=registry, runtime=SimpleNamespace(process_state=object(), auth=object()), telemetry=object(),
        event_client=object(), record_event=registry.append_event, client_factory=lambda _config: Client([snapshot("OL")]),
        store=StateStore(str(state_path)),
    )
    config = DeviceConfig(id="server", config_id="server", device_id="server", host="upsd.lan")
    await service.configure(config, {"config_id": "server", "device_id": "server"})
    assert "server" in StateStore(str(state_path)).load()
    assert_private_state(state_path)
    assert await service.remove("server") is True
    assert "server" not in StateStore(str(state_path)).load()


@pytest.mark.asyncio
async def test_structurally_corrupt_persistence_is_filtered(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("piphi_network_nut.service.schedule_telemetry_delivery", lambda **_kwargs: None)
    state_path = tmp_path / "private" / "state.json"
    StateStore(str(state_path)).save({})
    state_path.write_text('{"server":{"last_good":{"ups":["bad"]},"baseline":{"ups":"bad","other":{"on_battery":1,"low_battery":false}}}}')
    registry = Registry()
    service = NUTRuntimeService(
        registry=registry, runtime=SimpleNamespace(process_state=object(), auth=object()), telemetry=object(),
        event_client=object(), record_event=registry.append_event, client_factory=lambda _config: Client([snapshot("OL")]),
        store=StateStore(str(state_path)),
    )
    config = DeviceConfig(id="server", config_id="server", device_id="server", host="upsd.lan")
    await service.configure(config, {"config_id": "server", "device_id": "server"})
    assert service._active["server"].baseline["ups1"] == {"on_battery": False, "low_battery": False}
    assert "other" not in service._active["server"].baseline
    await service.close()
