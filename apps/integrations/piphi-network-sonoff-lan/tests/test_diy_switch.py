from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from piphi_network_sonoff_lan import state
from piphi_network_sonoff_lan.diy import diy_origin, read_switch_state
from piphi_network_sonoff_lan.main import app
from piphi_network_sonoff_lan.schemas import DeviceConfig


@pytest.mark.anyio
async def test_reads_actual_switch_state_from_documented_endpoint() -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"seq": 1, "error": 0, "data": {"switch": "on"}})

    state_on = await read_switch_state(
        "127.0.0.1:8081", "100000140e", transport=httpx.MockTransport(handle)
    )
    assert state_on is True
    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert str(requests[0].url) == "http://127.0.0.1:8081/zeroconf/info"
    assert json.loads(requests[0].content) == {"deviceid": "100000140e", "data": {}}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "payload",
    [
        {"error": 401, "data": {"switch": "on"}},
        {"error": 0, "data": {"switches": [{"switch": "on"}]}},
        {"error": 0, "data": {"switch": "unknown"}},
    ],
)
async def test_rejects_encrypted_multi_channel_and_invalid_responses(
    payload: dict,
) -> None:
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, json=payload))
    with pytest.raises(ValueError):
        await read_switch_state("127.0.0.1", "100000140e", transport=transport)


@pytest.mark.parametrize("host", ["example.com", "8.8.8.8", "127.0.0.1/path", "user@127.0.0.1"])
def test_nonlocal_or_ambiguous_hosts_rejected(host: str) -> None:
    with pytest.raises(ValueError):
        diy_origin(host)


@pytest.mark.anyio
async def test_invalid_device_id_never_sends_request() -> None:
    transport = httpx.MockTransport(lambda _request: (_ for _ in ()).throw(AssertionError))
    with pytest.raises(ValueError, match="device ID"):
        await read_switch_state("127.0.0.1", "bad id", transport=transport)


@pytest.mark.anyio
async def test_dns_rebinding_to_public_address_never_sends_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()

    async def public_result(*_args, **_kwargs):
        return [(2, 1, 6, "", ("8.8.8.8", 8081))]

    transport = httpx.MockTransport(
        lambda _request: (_ for _ in ()).throw(AssertionError("request must not be sent"))
    )
    monkeypatch.setattr(loop, "getaddrinfo", public_result)
    with pytest.raises(ValueError, match="outside the local network"):
        await read_switch_state("switch.local", "100000140e", transport=transport)


@pytest.mark.anyio
async def test_poll_survives_dns_failure_and_reads_new_switch_state(monkeypatch) -> None:
    entry = state.make_entry(
        DeviceConfig(id="dns-test", host="switch.local", diy_device_id="100000140e")
    )
    now = 0
    ticks = 0
    replies = iter(["on", "off"])

    async def resolve(*args, **kwargs):
        if ticks == 2:
            raise socket.gaierror("offline")
        return [(2, 1, 6, "", ("192.168.1.10", 8081))]

    def respond(request):
        assert request.url.path == "/zeroconf/info"
        return httpx.Response(200, json={"error": 0, "data": {"switch": next(replies)}})

    async def read(host, device_id):
        return await read_switch_state(host, device_id, transport=httpx.MockTransport(respond))

    async def tick(seconds):
        nonlocal ticks, now
        await asyncio.sleep(0)
        ticks += 1
        if ticks == 3:
            failed = entry["latest_state"]
            assert failed["stale"] is True and failed["switch_on"] is True
            assert failed["available"] is False
            assert entry["next_poll_at"] == now + 60
        if ticks >= 4:
            raise asyncio.CancelledError
        now = entry.get("next_poll_at", 0)

    monkeypatch.setattr(state, "asyncio", Mock(wraps=asyncio, sleep=tick))
    monkeypatch.setattr(state, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    monkeypatch.setattr(state, "read_switch_state", read)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    state.registry.set(entry["config_id"], entry)
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(state.poll_diy_devices(), timeout=2)
        assert entry["latest_state"]["switch_on"] is False
        assert entry["latest_state"]["stale"] is False
        assert entry["consecutive_failures"] == 0
    finally:
        await state.remove_config(entry["config_id"])


@pytest.mark.anyio
async def test_runtime_publishes_actual_state_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = state.make_entry(
        DeviceConfig(id="sonoff-diy-test", host="127.0.0.1", diy_device_id="100000140e")
    )
    state.registry.set(entry["config_id"], entry)

    async def successful_read(_host: str, _device_id: str) -> bool:
        return False

    monkeypatch.setattr(state, "read_switch_state", successful_read)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)
    try:
        successful = await state.refresh_entry(entry)
        assert successful["connected"] is True
        assert successful["available"] is True
        assert successful["stale"] is False
        assert successful["switch_on"] is False

        async def failed_read(_host: str, _device_id: str) -> bool:
            raise ValueError("encrypted")

        monkeypatch.setattr(state, "read_switch_state", failed_read)
        failed = await state.refresh_entry(entry)
        assert failed["connected"] is False
        assert failed["available"] is False
        assert failed["stale"] is True
        assert failed["switch_on"] is False
        assert failed["reason"] == "diy_info_failed"
    finally:
        state.registry.remove(entry["config_id"])


@pytest.mark.anyio
async def test_refreshes_serialize_and_recovery_events_are_deduplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = state.make_entry(
        DeviceConfig(id="serialized", host="127.0.0.1", diy_device_id="100000140e")
    )
    state.registry.set(entry["config_id"], entry)
    event_offset = len(state.registry.recent_events)
    active = 0
    maximum = 0
    outcomes = iter([True, TimeoutError(), TimeoutError(), False])

    async def fake_read(_host: str, _device_id: str) -> bool:
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        await asyncio.sleep(0)
        active -= 1
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(state, "read_switch_state", fake_read)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)
    try:
        await state.refresh_entry(entry)
        await asyncio.gather(state.refresh_entry(entry), state.refresh_entry(entry))
        recovered = await state.refresh_entry(entry)
        assert maximum == 1
        assert recovered["switch_on"] is False
        event_types = [event["event_type"] for event in state.registry.recent_events[event_offset:]]
        assert event_types.count("device.unavailable") == 1
        assert event_types.count("device.recovered") == 1
    finally:
        await state.remove_config(entry["config_id"])


@pytest.mark.anyio
@pytest.mark.parametrize("failed", [False, True])
async def test_obsolete_refresh_cannot_publish_after_replacement(monkeypatch, failed):
    old = DeviceConfig(id="reuse", host="old.local", diy_device_id="100000140e")
    new = DeviceConfig(id="reuse", host="new.local", diy_device_id="100000140f")
    entry = state.make_entry(old)
    entry["status"] = "available" if failed else "unavailable"
    state.registry.set("reuse", entry)
    entered = asyncio.Event()
    release = asyncio.Event()
    reads = []
    sent = []

    async def read(host, device_id):
        reads.append(device_id)
        if device_id == old.diy_device_id:
            entered.set()
            await release.wait()
            if failed:
                raise TimeoutError
            return True
        return False

    monkeypatch.setattr(state, "read_switch_state", read)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: sent.append(kw))
    active = asyncio.create_task(state.refresh_entry(entry))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        queued = asyncio.create_task(state.refresh_entry(entry))
        await asyncio.sleep(0)
        await state.remove_config("reuse")
        await state.apply_config(new)
        events = list(state.registry.recent_events)
        release.set()
        results = await asyncio.wait_for(asyncio.gather(active, queued), 2)
        assert [item["metrics"]["switch_on"] for item in sent] == [False]
        assert state.registry.state_snapshots["reuse"]["state"]["switch_on"] is False
        assert reads == [old.diy_device_id, new.diy_device_id]
        assert state.registry.recent_events == events
        assert all(not result["connected"] for result in results)
    finally:
        release.set()
        await state.remove_config("reuse")


@pytest.mark.anyio
async def test_unconfigured_runtime_has_no_demo_entity() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver",
        headers={"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "test-token"},
    ) as client:
        assert all(
            item["id"] != "demo-device"
            for item in (await client.get("/entities")).json()["entities"]
        )
        assert not (await client.post("/discover", json={})).json().get("devices")


@pytest.mark.anyio
async def test_configuration_requires_diy_device_id() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver",
        headers={"X-Container-Id": "owned", "X-PiPhi-Integration-Token": "test-token"},
    ) as client:
        response = await client.post("/config", json={"id": "missing-diy-id", "host": "127.0.0.1"})
    assert response.status_code == 422


def test_widget_is_read_only_and_bound_to_switch_state() -> None:
    root = Path(__file__).parents[1]
    package = json.loads((root / "experiences/diy_switch/package.source.json").read_text())
    widget = package["widgets"][0]
    assert widget["runtime"] == "declarative"
    assert widget["binding_slots"][0]["capability_requirements"] == ["switch_on"]
    assert widget["binding_slots"][0]["binding_modes"] == ["read"]
