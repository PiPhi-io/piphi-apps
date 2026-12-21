import asyncio
import threading

import httpx
import pytest

from piphi_modbus_rtu_sidecar import state
from piphi_modbus_rtu_sidecar.main import app
from piphi_modbus_rtu_sidecar.transport import SerialRTUSession


pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def buses(monkeypatch, scripted_session_factory, sidecar_config):
    monkeypatch.setattr(state, "session_factory", scripted_session_factory)
    for key in ("retire", "sibling"):
        await state.apply_config(sidecar_config(key))
    try:
        yield state.controllers["retire"], state.controllers["sibling"]
    finally:
        for session in scripted_session_factory.sessions:
            session.close_error = None
        for key in ("retire", "sibling"):
            await state.remove_config(key)


async def test_failed_close_is_retryable_through_both_parent_routes(buses, bearer_headers):
    original, sibling = buses
    original.session.close_error = OSError("private adapter detail")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://sidecar", headers=bearer_headers
    ) as client:
        for path in ("/deconfigure", "/deconfigure/retire"):
            result = await client.post(path, json={"config_id": "retire"})
            assert result.status_code == 409
            assert "private adapter detail" not in result.text
        assert state.controllers["retire"] is original
        assert state.registry.get("retire") is not None
        assert original.session.close_calls == 2
        with pytest.raises(RuntimeError):
            await original.refresh_point("value")
        with pytest.raises((RuntimeError, ValueError)):
            await state.apply_config(original.config)
        assert (await sibling.refresh_point("value"))["quality"] == "good"
        original.session.close_error = None
        response = (await client.post("/deconfigure/retire")).json()
        assert response == {
            "status": "deconfigured", "config_id": "retire", "removed": True,
            "metadata": {"remaining_configs": ["sibling"]},
        }
        assert original.session.close_calls == 3
        assert (await client.post("/deconfigure/retire")).json()["removed"] is False
        assert state.controllers["sibling"] is sibling and sibling.session.opened


async def test_cancelled_close_retains_owner_and_blocks_reconnect(buses, monkeypatch):
    original, sibling = buses
    entered = asyncio.Event()
    close = original.session.close

    async def blocked_close():
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(original.session, "close", blocked_close)
    removal = asyncio.create_task(state.remove_config("retire"))
    await asyncio.wait_for(entered.wait(), 1)
    removal.cancel()
    with pytest.raises(asyncio.CancelledError):
        await removal
    monkeypatch.setattr(original.session, "close", close)
    assert state.controllers.get("retire") is original
    with pytest.raises(RuntimeError):
        await original.reconnect()
    assert await state.remove_config("retire")
    assert not original.session.opened and sibling.session.opened


async def test_removal_fences_inflight_replacement(buses, monkeypatch, scripted_session_factory):
    original, sibling = buses
    entered, release = asyncio.Event(), asyncio.Event()
    factory = scripted_session_factory

    def delayed(config):
        session = factory(config)
        open_session = session.open

        async def probe():
            entered.set()
            await release.wait()
            await open_session()

        session.open = probe
        return session

    monkeypatch.setattr(state, "session_factory", delayed)
    replacement = asyncio.create_task(state.apply_config(original.config))
    await asyncio.wait_for(entered.wait(), 1)
    removal = asyncio.create_task(state.remove_config("retire"))
    await asyncio.sleep(0)
    release.set()
    applied, removed = await asyncio.gather(replacement, removal, return_exceptions=True)
    assert isinstance(applied, (RuntimeError, ValueError)) and removed is True
    assert not original.session.opened and not factory.sessions[-1].opened
    assert "retire" not in state.controllers and state.registry.get("retire") is None
    assert state.get_controller("sibling") is sibling


async def test_failed_replacement_close_keeps_old_owner_and_discards_probe(
    buses, scripted_session_factory,
):
    original, sibling = buses
    original.session.close_error = OSError("busy")
    with pytest.raises(OSError):
        await state.apply_config(original.config.model_copy(update={"baud_rate": 19200}))
    assert state.controllers["retire"] is original
    assert not scripted_session_factory.sessions[-1].opened
    assert sibling.session.opened
    original.session.close_error = None
    assert await state.remove_config("retire")
    assert original.session.close_calls == 2


async def test_retirement_drains_active_read_and_rejects_queued_work(buses, monkeypatch):
    original, sibling = buses
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def read(_point):
        calls.append("read")
        entered.set()
        await release.wait()
        raise OSError("stale read")

    monkeypatch.setattr(original.session, "read", read)
    first = asyncio.create_task(original.refresh_point("value"))
    await asyncio.wait_for(entered.wait(), 1)
    queued = asyncio.create_task(original.refresh_point("value"))
    removal = asyncio.create_task(state.remove_config("retire"))
    await asyncio.sleep(0)
    try:
        assert original.session.close_calls == 0
        assert (await sibling.refresh_point("value"))["quality"] == "good"
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(original.refresh_point("value"), 1)
    finally:
        release.set()
        results = await asyncio.gather(first, queued, removal, return_exceptions=True)
    assert all(isinstance(result, RuntimeError) for result in results[:2])
    assert results[2] is True and calls == ["read"]
    assert original.session.open_calls == original.session.close_calls == 1
    assert state.registry.get("retire") is None


@pytest.mark.parametrize("cancel", ["never", "queued", "before_queue"])
async def test_close_drains_worker_even_if_caller_cancelled(sidecar_config, cancel):
    config = sidecar_config("worker", queue_capacity=2)
    session = SerialRTUSession(config)
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    order = []

    class Port:
        def close(self):
            order.append("close")

    def read(_point):
        order.append("read")
        loop.call_soon_threadsafe(started.set)
        assert release.wait(3)
        order.append("done")
        return [42]

    session._serial = Port()
    session._read_sync = read
    point = config.registers[0]
    reading = asyncio.create_task(session.read(point))
    await asyncio.wait_for(started.wait(), 1)
    if cancel == "before_queue":
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
    queued = asyncio.create_task(session.read(point))
    await asyncio.sleep(0)
    if cancel == "queued":
        reading.cancel()
    closing = asyncio.create_task(session.close())
    await asyncio.sleep(0)
    release.set()
    first, second, closed = await asyncio.gather(reading, queued, closing, return_exceptions=True)
    assert order == ["read", "done", "close"]
    if cancel == "never":
        assert first == [42]
    else:
        assert isinstance(first, asyncio.CancelledError)
    assert isinstance(second, RuntimeError) and closed is None
    assert session.queue.pending == 0
    with pytest.raises(RuntimeError):
        await session.read(point)


async def test_cancelled_native_close_is_drained_before_retry(sidecar_config):
    session = SerialRTUSession(sidecar_config())
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    calls = []

    class Port:
        def close(self):
            calls.append("close")
            if len(calls) == 1:
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(3)
                calls.append("failed")
                raise OSError("busy")

    session._serial = Port()
    closing = asyncio.create_task(session.close())
    await asyncio.wait_for(entered.wait(), 1)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    retry = asyncio.create_task(session.close())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(retry, 2)
    assert calls == ["close", "failed", "close"] and session._serial is None


async def test_descriptor_survives_failed_close(sidecar_config):
    session = SerialRTUSession(sidecar_config())

    class Port:
        calls = 0

        def close(self):
            self.calls += 1
            if self.calls == 1:
                raise OSError("busy")

    port = Port()
    session._serial = port
    with pytest.raises(OSError):
        await session.close()
    await session.close()
    assert port.calls == 2 and session._serial is None
