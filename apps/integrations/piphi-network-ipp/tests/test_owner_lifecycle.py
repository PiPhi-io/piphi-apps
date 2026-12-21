import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from piphi_network_ipp import lifecycle, state
from piphi_network_ipp.main import app
from piphi_network_ipp.schemas import DeviceConfig


def config():
    return DeviceConfig(id="p", uri="ipps://printer.local/ipp/print", container_id="ipp-container",
                        integration_id="piphi-network-ipp", password="fixture-only")


@pytest.mark.parametrize("cancel_at_shutdown", [False, True])
async def test_unregistered_candidate_closed_on_cancellation(monkeypatch, cancel_at_shutdown):
    started = asyncio.Event()

    async def fetch():
        started.set()
        await asyncio.Event().wait()

    client = Mock(fetch=fetch, close=AsyncMock(side_effect=OSError("cleanup failed")))
    monkeypatch.setattr(state, "client_factory", lambda _: client)
    async with asyncio.timeout(2):
        candidate = asyncio.create_task(state.apply_config(config()))
        try:
            await started.wait()
            if cancel_at_shutdown:
                await state.shutdown()
                assert candidate.cancelled()
            else:
                candidate.cancel("cancel probe")
                with pytest.raises(asyncio.CancelledError, match="cancel probe"):
                    await candidate
            client.close.assert_awaited_once()
            assert not state.registry.entries
        finally:
            candidate.cancel()
            await asyncio.gather(candidate, return_exceptions=True)


@pytest.mark.parametrize("failure", ["startup", "poll", "normal"])
async def test_owner_exit_detaches_entries_even_on_failure(monkeypatch, failure):
    client = Mock(close=AsyncMock())
    old = {"config_id": "p", "config_private": state._config_for_storage(config()), "client": client}
    pending = []
    polled = asyncio.Event()

    async def startup(runtime, core):
        state.registry.set("p", old)
        state.registry.update_state("p", {"available": True})
        state.registry.append_event({"event_type": "old"})
        runtime.set_current_generation(42)
        task = asyncio.create_task(asyncio.Event().wait())
        pending.append(task)
        state._track_task(task)
        if failure == "startup":
            raise RuntimeError("startup")

    async def poll():
        polled.set()
        if failure == "poll":
            raise RuntimeError("poll")
        await asyncio.Event().wait()

    monkeypatch.setattr(lifecycle, "startup_sync", startup)
    monkeypatch.setattr(lifecycle, "poll_printers", poll)
    monkeypatch.setattr(lifecycle, "mark_polling_task_dead", Mock())
    factory = Mock(side_effect=AssertionError("stale credentials reused"))
    monkeypatch.setattr(state, "client_factory", factory)
    try:
        async with asyncio.timeout(2):
            try:
                async with lifecycle.lifespan(app):
                    await polled.wait()
            except RuntimeError as exc:
                assert str(exc) == failure
            else:
                assert failure == "normal"
            client.close.assert_awaited_once()
            assert pending[0].cancelled() and not state._background_tasks
            assert not state.registry.entries and not state.registry.state_snapshots
            assert not state.registry.recent_events and not state._entry_locks
            assert not old.get("config_private") and old.get("client") is None
            assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token
            assert state.config_sync.get_current_generation() is None
            monkeypatch.setenv("PIPHI_CONTAINER_ID", "new-owner")
            await state.refresh_entry(old)
            factory.assert_not_called()
    finally:
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        state.runtime.set_current_generation(None)


@pytest.mark.parametrize("during_fetch", [False, True])
async def test_changed_owner_cannot_recreate_client_or_publish_late_read(monkeypatch, during_fetch):
    started = asyncio.Event()
    release = asyncio.Event()

    async def fetch():
        started.set()
        await release.wait()
        raise OSError("stale read")

    store = Mock()
    store.load.return_value = {"entries": {"p": {
        "config": state._config_for_storage(config()), "uuid": "printer", "state": {},
    }}}
    client = Mock(fetch=fetch, close=AsyncMock())
    factory = Mock(return_value=client)
    monkeypatch.setattr(state, "_store", lambda: store)
    monkeypatch.setattr(state, "client_factory", factory)
    assert state.restore_persisted_state() == 1
    entry = state.registry.get("p")
    before = state.registry.state_snapshots["p"]
    async with asyncio.timeout(2):
        try:
            if during_fetch:
                task = asyncio.create_task(state.refresh_entry(entry))
                await started.wait()
            monkeypatch.setenv("PIPHI_INTEGRATION_ID", "new-installation")
            release.set()
            if during_fetch:
                assert await task == {}
            else:
                assert await state.refresh_entry(entry) == {}
                factory.assert_not_called()
            assert state.registry.state_snapshots["p"] is before
            store.save.assert_not_called()
        finally:
            await state.shutdown()


async def test_shutdown_cancels_active_read_before_close(monkeypatch):
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def fetch():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    closed = []

    async def close():
        closed.append(stopped.is_set())

    client = Mock(fetch=fetch, close=close)
    old = {"config_id": "p", "config_private": state._config_for_storage(config()), "client": client}
    state.registry.set("p", old)
    async with asyncio.timeout(2):
        task = asyncio.create_task(state.refresh_entry(old))
        await started.wait()
        await state.shutdown()
        assert task.cancelled()
        assert closed == [True]


async def test_new_owner_can_read_only_its_own_restored_printer(monkeypatch):
    saved = {"config": state._config_for_storage(config()), "uuid": "printer", "state": {}}
    store = Mock(load=Mock(return_value={"entries": {"p": saved}}))
    monkeypatch.setattr(state, "_store", lambda: store)
    snapshot = state.PrinterSnapshot(
        uuid="printer", serial=None, name="Fixture", manufacturer=None, model=None,
        firmware=None, state="idle", reasons=(), message=None, markers=(), counters={},
        supported_counters=(),
    )
    client = Mock(fetch=AsyncMock(return_value=snapshot), close=AsyncMock())
    factory = Mock(return_value=client)
    monkeypatch.setattr(state, "client_factory", factory)
    assert state.restore_persisted_state() == 1
    retired = state.registry.get("p")
    await state.shutdown()
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "new-owner")
    assert state.restore_persisted_state() == 0
    assert await state.refresh_entry(retired) == {}
    factory.assert_not_called()
    saved["config"] = {**saved["config"], "container_id": "new-owner", "password": "new-fixture"}
    assert state.restore_persisted_state() == 1
    try:
        refreshed = await state.refresh_entry(state.registry.get("p"))
        assert refreshed["available"] is True
        assert factory.call_args.args[0].password.get_secret_value() == "new-fixture"
        store.save.assert_called_once()
    finally:
        await state.shutdown()
    client.close.assert_awaited_once()
