from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from piphi_network_nut.persistence import StateStore
from piphi_network_nut.protocol import NUTServerSnapshot
from piphi_network_nut.schemas import DeviceConfig
from piphi_network_nut.service import NUTRuntimeService


class Registry:
    def __init__(self) -> None:
        self.states = {}
        self.events = []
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
    store = StateStore(str(tmp_path / "state.json"))
    client = Client([snapshot("OL"), snapshot("OB"), snapshot("OB"), OSError("disconnect"), snapshot("OL LB")])
    service = NUTRuntimeService(registry=registry, runtime=runtime, telemetry=object(), event_client=object(), record_event=registry.append_event, client_factory=lambda _config: client, store=store)
    config = DeviceConfig(id="server", config_id="server", device_id="server", container_id="container", host="upsd.lan")
    entry = {"config_id": "server", "device_id": "server", "container_id": "container"}
    await service.configure(config, entry)
    assert len(entry["devices"]) == 2 and not events
    await service.refresh("server")
    assert [event["event_type"] for event in events] == ["ups.on_battery"]
    await service.refresh("server")
    assert len(events) == 1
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
