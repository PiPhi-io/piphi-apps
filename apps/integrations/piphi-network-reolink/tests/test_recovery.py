from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from piphi_network_reolink import state
from piphi_network_reolink.push import BoundedPushQueue, PushSignal
from piphi_network_reolink.reolink_client import ReolinkClient
from piphi_network_reolink.schemas import DeviceConfig
from piphi_network_reolink.security import validate_local_host


def snapshot() -> dict:
    path = Path(__file__).parent / "fixtures" / "models" / "nvr-two-channel.json"
    return json.loads(path.read_text(encoding="utf-8"))


class Transport:
    def __init__(self, data: dict) -> None:
        self.data = data
        self.closed = False

    async def refresh(self) -> dict:
        return copy.deepcopy(self.data)

    async def close(self) -> None:
        self.closed = True


@pytest.mark.anyio
async def test_refresh_identity_mismatch_marks_last_good_stale(monkeypatch) -> None:
    original = snapshot()
    transport = Transport(original)

    async def connect(**_kwargs):
        return transport

    monkeypatch.setattr(state.runtime_data, "client_connector", connect)
    await state.apply_config(
        DeviceConfig(id="identity", host="192.168.1.20", username="fixture", password="fixture")
    )
    try:
        entry = state.registry.get("identity")
        transport.data = {**original, "hardware_id": "replacement"}
        result = await state.refresh_entry(entry)
        assert result["stale"] is True
        assert result["connected"] is False
        assert entry["last_error_category"] == "device_identity_mismatch"
        assert entry["availability"] == "unavailable"
        assert entry["hardware_id"] == original["hardware_id"]
        assert entry["channels"] == original["channels"]
        published = state.registry.state_snapshots["identity"]["state"]
        assert all(not c["connected"] for c in published["channels"].values())
        assert transport.closed
        assert "identity" not in state.runtime_data.clients
        persisted = state.runtime_data.inventory_store.load()["identity"]
        assert persisted["hardware_id"] == original["hardware_id"]
        assert persisted["channels"] == original["channels"]
        transport.data = original
        recovered = await state.refresh_entry(entry)
        assert recovered["connected"] is True
        assert entry["availability"] == "online"
        assert (
            len(
                [
                    e
                    for e in state.registry.recent_events
                    if e["event_type"] == "device.restored" and e.get("config_id") == "identity"
                ]
            )
            == 1
        )
    finally:
        await state.remove_config("identity")


@pytest.mark.anyio
async def test_push_worker_continues_after_identity_mismatch(monkeypatch) -> None:
    original = snapshot()
    transport = Transport(original)

    async def connect(**_kwargs):
        return transport

    monkeypatch.setattr(state.runtime_data, "client_connector", connect)
    await state.apply_config(
        DeviceConfig(
            id="push-identity", host="192.168.1.20", username="fixture", password="fixture"
        )
    )
    queue = BoundedPushQueue()
    worker = asyncio.create_task(queue.run(state.process_push_signal))
    try:
        transport.data = {**original, "hardware_id": "replacement"}
        queue.offer(PushSignal("push-identity", "mismatch", {}))
        await asyncio.wait_for(queue.queue.join(), timeout=1)
        assert not worker.done()
        assert state.registry.get("push-identity")["availability"] == "unavailable"
        transport.data = original
        queue.offer(PushSignal("push-identity", "recovered", {}))
        await asyncio.wait_for(queue.queue.join(), timeout=1)
        assert state.registry.get("push-identity")["availability"] == "online"
        assert not worker.done()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await state.remove_config("push-identity")


@pytest.mark.anyio
async def test_push_worker_isolates_handler_failure_and_propagates_cancellation() -> None:
    queue = BoundedPushQueue()
    handled = []
    entered = asyncio.Event()

    async def handler(signal):
        handled.append(signal.event_id)
        if signal.event_id == "failure":
            raise RuntimeError("fixture failure")
        entered.set()
        await asyncio.Future()

    queue.offer(PushSignal("fixture", "failure", {}))
    queue.offer(PushSignal("fixture", "blocked", {}))
    worker = asyncio.create_task(queue.run(handler))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        assert handled == ["failure", "blocked"]
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
        await asyncio.wait_for(queue.queue.join(), timeout=1)
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


@pytest.mark.anyio
@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="Pinned SDK Baichuan has no supported resolver hook; hostname pinning remains unresolved",
)
async def test_dns_answer_change_cannot_escape_validated_camera_target(monkeypatch) -> None:
    """Exercise SDK hostname retention with all resolution/transport calls faked."""
    import reolink_aio.api
    from reolink_aio.baichuan.tcp_protocol import BaichuanTcpConnection

    from piphi_network_reolink import reolink_client

    answers = iter(["192.168.1.20", "8.8.8.8"])
    destinations = []

    def resolver(_host, *_args, **_kwargs):
        return [(2, 1, 6, "", (next(answers), 0))]

    monkeypatch.setattr(
        reolink_client,
        "validate_local_host",
        lambda host: validate_local_host(host, resolver=resolver),
    )

    async def host_data(upstream):
        # Exercise the real SDK's TCP path, with its event-loop I/O boundary faked.
        connection = BaichuanTcpConnection(upstream.baichuan._host, 9000, None, None)

        async def create_connection(_factory, host, _port):
            destinations.append(resolver(host)[0][4][0])
            return None, None

        connection._loop = SimpleNamespace(create_connection=create_connection)
        await connection._create_connection()

    async def no_io(_upstream):
        pass

    monkeypatch.setattr(reolink_aio.api.Host, "get_host_data", host_data)
    monkeypatch.setattr(reolink_aio.api.Host, "get_states", no_io)
    monkeypatch.setattr(reolink_aio.api.Host, "logout", no_io)
    monkeypatch.setattr(ReolinkClient, "snapshot", lambda _self: snapshot())
    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    try:
        assert destinations == ["192.168.1.20"]
    finally:
        await client.close()
        # This test replaces logout to guarantee no network access.
        await client._host._aiohttp_session.close()
