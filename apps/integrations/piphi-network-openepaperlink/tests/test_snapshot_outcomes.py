import asyncio
import errno
import os
import threading
from types import SimpleNamespace

import httpx
import pytest
from piphi_runtime_kit_python import RuntimeConfigSnapshot

from piphi_network_openepaperlink import persistence, state
from piphi_network_openepaperlink.ap import AccessPointSnapshot, TagObservation
from piphi_network_openepaperlink.main import app
from piphi_network_openepaperlink.schemas import DeviceConfig

pytestmark = pytest.mark.anyio


@pytest.fixture
async def client(monkeypatch):
    async def fetch(host):
        return AccessPointSnapshot((TagObservation("0011223344556677", 1),))

    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "fixture")
    monkeypatch.setattr(state, "snapshot_fetcher", fetch)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        headers={"X-PiPhi-Integration-Token": "fixture", "X-Container-Id": "oepl-container"},
    ) as session:
        await state.apply_config(DeviceConfig(id="old", host="192.168.1.2"))
        yield session


def fail_sync(patch, published):
    # Use a real rename, with a stand-in directory descriptor on Windows.
    parent = persistence.state_path().parent
    real_open, real_sync, real_close = os.open, os.fsync, os.close
    directory = 987654

    def open_file(name, *args, **kwargs):
        return directory if name == parent else real_open(name, *args, **kwargs)

    def sync(fd):
        if (fd == directory) == published:
            raise OSError(errno.EIO, "private storage detail")
        real_sync(fd)

    patch.setattr(persistence, "sys", SimpleNamespace(platform="linux"))
    patch.setattr(os, "open", open_file)
    patch.setattr(os, "fsync", sync)
    patch.setattr(os, "close", lambda fd: None if fd == directory else real_close(fd))


def check_reopened():
    reopened = persistence.load_state(persistence.state_path())
    assert reopened == state.persisted_state == state._persistable_entries()


@pytest.mark.parametrize("published", [False, True])
async def test_generation_tracks_publication_and_retry(client, monkeypatch, published):
    state.config_sync.mark_generation(4)
    snapshot = RuntimeConfigSnapshot(container_id="sync", generation=6).model_copy(
        update={"configs": [DeviceConfig(id="new", host="192.168.1.3")]}
    )
    with monkeypatch.context() as patch:
        fail_sync(patch, published)
        with pytest.raises(OSError):
            await state.apply_config_snapshot(snapshot)
    assert state.registry.ids() == (["new"] if published else ["old"])
    assert state.config_sync.get_current_generation() == (6 if published else 4)
    check_reopened()
    health = (await client.get("/health")).json()
    assert health["status"] == "degraded"
    assert health["metadata"]["snapshot_persistence"] == (
        "durability_uncertain" if published else "write_failed"
    )
    if published:
        stale = await state.apply_config_snapshot(snapshot.model_copy(update={"generation": 5}))
        assert stale.status == "stale_ignored"
        assert (await client.get("/health")).json()["status"] == "degraded"
    assert (await state.apply_config_snapshot(snapshot)).status == "synced"
    assert (await client.get("/health")).json()["status"] == "ok"
    check_reopened()


@pytest.mark.parametrize("remove", [False, True])
async def test_config_api_reports_publication_and_can_retry(client, monkeypatch, remove):
    route = "/deconfigure/old" if remove else "/config"
    body = {} if remove else {"id": "new", "host": "192.168.1.3"}
    with monkeypatch.context() as patch:
        fail_sync(patch, True)
        response = await client.post(route, json=body)
    assert response.status_code == 503
    assert response.json()["detail"] == {
        "snapshot_persistence": "durability_uncertain",
        "published": True,
    }
    assert "private storage detail" not in response.text
    assert set(state.registry.ids()) == (set() if remove else {"old", "new"})
    check_reopened()
    assert (await client.post(route, json=body)).status_code == 200
    assert (await client.get("/health")).json()["status"] == "ok"
    check_reopened()


@pytest.mark.parametrize("published", [False, True])
@pytest.mark.parametrize("offline", [False, True])
async def test_refresh_failure_receipts_and_poll_recovery(client, monkeypatch, published, offline):
    async def changed(host):
        if offline:
            raise httpx.ConnectError("offline")
        return AccessPointSnapshot(())

    monkeypatch.setattr(state, "snapshot_fetcher", changed)
    entry = state.registry.get("old")
    device = entry["device_id"]
    payload = {"config_id": "old", "device_id": device, "entity_id": device, "command": "refresh"}
    original = persistence.load_state()
    with monkeypatch.context() as patch:
        fail_sync(patch, published)
        response = await client.post("/command", json=payload)
        assert response.json()["status"] == "failed"
        assert "private storage detail" not in response.text
        assert "snapshot" in response.json()["error"].lower()
        receipt = (await client.get("/state?refresh=true&refresh_request_id=manual")).json()
        assert receipt["refresh"]["status"] == "failed"
        assert not receipt["refresh"]["performed"]
        assert (persistence.load_state() != original) == published
        check_reopened()
        await poll_once(monkeypatch)
        health = (await client.get("/health")).json()
        assert health["status"] == "degraded"
        diagnostics = (await client.get("/diagnostics")).json()["diagnostics"]
        assert diagnostics["snapshot_persistence"] == (
            "durability_uncertain" if published else "write_failed"
        )
        check_reopened()
    await poll_once(monkeypatch)
    assert (await client.get("/health")).json()["status"] == "ok"
    check_reopened()


async def poll_once(monkeypatch):
    state.registry.get("old")["next_poll_at"] = 0
    ticks = 0

    async def sleep(seconds):
        nonlocal ticks
        ticks += 1
        if ticks > 1:
            raise asyncio.CancelledError

    with monkeypatch.context() as patch:
        patch.setattr(asyncio, "sleep", sleep)
        with pytest.raises(asyncio.CancelledError):
            await state.poll_access_points()
    assert ticks == 2


@pytest.mark.parametrize("operation", ["refresh", "sync", "apply", "remove"])
@pytest.mark.parametrize("outcome", ["saved", "write_failed", "durability_uncertain"])
async def test_cancelled_writer_finishes_before_next_mutation(
    client, monkeypatch, operation, outcome
):
    # Contended asyncio locks bind to the test's event loop.
    monkeypatch.setattr(state, "config_lock", asyncio.Lock())
    state.config_sync.mark_generation(4)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()
    finished = threading.Event()
    writes = []
    original = persistence.load_state()

    def blocked_save(records):
        writes.append(records)
        if len(writes) > 1:
            persistence.save_state(records)
            return
        loop.call_soon_threadsafe(started.set)
        try:
            assert release.wait(10)
            if outcome == "write_failed":
                raise OSError("before rename")
            persistence.save_state(records)
            if outcome == "durability_uncertain":
                raise persistence.SnapshotDurabilityUncertain("after rename")
        finally:
            finished.set()

    async def changed(host):
        return AccessPointSnapshot(())

    monkeypatch.setattr(state, "state_saver", blocked_save)
    monkeypatch.setattr(state, "snapshot_fetcher", changed)
    new = DeviceConfig(id="new", host="192.168.1.3")
    snapshot = RuntimeConfigSnapshot(container_id="sync", generation=6).model_copy(
        update={"configs": [new]}
    )

    async def first():
        if operation == "refresh":
            await state.refresh_entry(state.registry.get("old"))
        elif operation == "sync":
            await state.apply_config_snapshot(snapshot)
        elif operation == "apply":
            await state.apply_config(new)
        else:
            await state.remove_config("old")

    async def observe_next_lock_holder():
        async with state.config_lock:
            assert finished.is_set()
            check_reopened()
            published = outcome != "write_failed"
            assert persistence.load_state() == (writes[0] if published else original)
            expected_generation = 6 if published and operation == "sync" else 4
            assert state.config_sync.get_current_generation() == expected_generation
            assert state.snapshot_persistence == ("ok" if outcome == "saved" else outcome)
            if operation == "refresh":
                metrics = state.registry.state_snapshots["old"]["state"]
                assert metrics["ap_tag_count"] == (0 if published else 1)

    async def successor():
        if operation == "refresh":
            await state.remove_config("old")
        elif operation == "apply":
            await state.refresh_entry(state.registry.get("old"))
        else:
            await state.apply_config_snapshot(snapshot.model_copy(update={"generation": 7}))

    writer = asyncio.create_task(first())
    try:
        await asyncio.wait_for(started.wait(), 5)
        writer.cancel("request cancelled")
        await asyncio.sleep(0)
        writer.cancel("cancelled again")
        observer = asyncio.create_task(observe_next_lock_holder())
        following = asyncio.create_task(successor())
        await asyncio.sleep(0)
        premature = writer.done() or observer.done() or following.done()
    finally:
        release.set()
    results = await asyncio.wait_for(
        asyncio.gather(writer, observer, following, return_exceptions=True), 10
    )
    assert await asyncio.to_thread(finished.wait, 5)
    assert not premature
    assert isinstance(results[0], asyncio.CancelledError)
    assert results[1:] == [None, None]
    assert len(writes) == 2
    assert persistence.load_state() == writes[1]
    check_reopened()
    assert state.snapshot_persistence == "ok"
    if operation == "refresh":
        assert state.registry.ids() == []
    elif operation != "apply":
        assert state.registry.ids() == ["new"]
        assert state.config_sync.get_current_generation() == 7
