import asyncio
from copy import deepcopy
import json

import httpx
import pytest

from piphi_modbus_rtu_sidecar import lifecycle, retirement, state
from piphi_modbus_rtu_sidecar.main import app


pytestmark = pytest.mark.anyio


async def cold_restart():
    await state.shutdown_controllers()
    for key in list(state.registry.ids()):
        state.registry.remove(key)
    state.config_sync.process_state.current_generation = None
    state.snapshot_fence.__init__()


async def core_rows(rows):
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda _: httpx.Response(200, json=[{"container_id": "bus", "config_data": row} for row in rows])
    )) as core:
        await lifecycle.startup_sync(state.runtime, core)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def sync_bus(monkeypatch, tmp_path, bearer_headers, scripted_session_factory, sidecar_config):
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(tmp_path / "snapshot.json"))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "bus")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "core")
    monkeypatch.setattr(state.runtime.auth, "container_id", "bus")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "core")
    monkeypatch.setattr(state.snapshot_fence, "lock", asyncio.Lock())
    monkeypatch.setattr(state, "session_factory", scripted_session_factory)
    configs = [sidecar_config(key) for key in ("snap-a", "snap-b", "snap-c")]
    snapshot = {
        "container_id": "bus", "generation": 12,
        "configs": [config.model_dump(mode="json", exclude_none=True) for config in configs],
    }
    # Seed sidecar-owned rows through its actual reconciliation boundary.
    await core_rows(snapshot["configs"][1:])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://sidecar", headers=bearer_headers
    ) as client:
        try:
            yield client, snapshot
        finally:
            for session in scripted_session_factory.sessions:
                session.close_error = None
            for config in configs:
                await state.remove_config(config.id)


@pytest.mark.parametrize("source", ["http", "startup"])
@pytest.mark.parametrize("container", ["bus", "parent", None])
async def test_snapshot_cannot_take_parent_registration(sync_bus, source, container, scripted_session_factory):
    client, snapshot = sync_bus
    row = snapshot["configs"][0]
    parent = {**row, "container_id": container}
    assert (await client.post("/config", json=parent)).status_code == 200
    owner = state.get_controller("snap-a")
    before = list(scripted_session_factory.events)
    if source == "startup":
        await core_rows([row])
    else:
        conflict = await client.post("/config/sync", json={**snapshot, "configs": [row]})
        assert conflict.status_code == 409 or conflict.json()["status"] == "stale_ignored"
    assert scripted_session_factory.events == before
    if source == "startup":
        await core_rows([])
    else:
        empty = await client.post("/config/sync", json={**snapshot, "configs": []})
        assert empty.json()["status"] == "synced"
        assert "snap-a" not in empty.json()["removed"]
        assert "snap-a" not in empty.json()["active_config_ids"]
    assert state.get_controller("snap-a") is owner and owner.session.opened
    assert (await client.post("/deconfigure/snap-a")).json()["removed"]


async def test_empty_http_snapshot_retains_parent_even_after_cold_restart(sync_bus):
    client, snapshot = sync_bus
    row = snapshot["configs"][0]
    assert (await client.post("/config", json={**row, "container_id": "parent"})).status_code == 200
    empty = await client.post("/config/sync", json={**snapshot, "configs": []})
    assert empty.json()["status"] == "synced"
    assert state.get_controller("snap-a").session.opened
    await cold_restart()
    await core_rows([row])
    assert "snap-a" not in state.controllers
    assert (await client.post("/config", json={**row, "container_id": "parent"})).status_code == 200


@pytest.mark.parametrize("keep", [0, 1])
async def test_authoritative_omission_after_restart_invalidates_replay(sync_bus, scripted_session_factory, keep):
    client, snapshot = sync_bus
    assert (await client.post("/config/sync", json=snapshot)).json()["status"] == "synced"
    await cold_restart()
    await core_rows(snapshot["configs"][:keep])
    assert set(state.registry.ids()) == {row["id"] for row in snapshot["configs"][:keep]}
    await cold_restart()
    before = list(scripted_session_factory.events)
    stale = await client.post("/config/sync", json=snapshot)
    assert stale.json()["status"] == "stale_ignored" and not stale.json()["applied"]
    await core_rows(snapshot["configs"])
    assert scripted_session_factory.events == before and not state.controllers
    newer = await client.post("/config/sync", json={**snapshot, "generation": 13})
    assert newer.json()["status"] == "synced"
    assert set(state.registry.ids()) == {"snap-a", "snap-b", "snap-c"}


async def test_equal_generation_requires_matching_snapshot_evidence(sync_bus, scripted_session_factory):
    client, snapshot = sync_bus
    assert (await client.post("/config/sync", json=snapshot)).json()["status"] == "synced"
    await cold_restart()
    before = list(scripted_session_factory.events)
    for change in ("missing", "settings", "additional"):
        changed = deepcopy(snapshot)
        rows = changed["configs"]
        if change == "missing":
            rows.pop()
        elif change == "settings":
            rows[0]["baud_rate"] = 38400
        else:
            rows.append({**rows[0], "id": "other", "serial_port": "/dev/serial/by-id/other"})
        response = await client.post("/config/sync", json=changed)
        assert response.json()["status"] == "stale_ignored"
        assert not state.controllers and scripted_session_factory.events == before
    replay = await client.post("/config/sync", json={**snapshot, "configs": snapshot["configs"][::-1]})
    assert replay.json()["status"] == "synced"
    assert set(replay.json()["active_config_ids"]) == {"snap-a", "snap-b", "snap-c"}
    before = list(scripted_session_factory.events)
    assert (await client.post("/config/sync", json=snapshot)).json()["status"] == "synced"
    assert scripted_session_factory.events == before


async def test_parent_cannot_overwrite_a_snapshot_key(sync_bus, scripted_session_factory):
    client, snapshot = sync_bus
    row = {**snapshot["configs"][1], "container_id": "parent"}
    owner = state.get_controller("snap-b")
    before = list(scripted_session_factory.events)
    assert (await client.post("/config", json=row)).status_code == 409
    assert state.get_controller("snap-b") is owner
    assert scripted_session_factory.events == before
    await cold_restart()
    assert (await client.post("/config", json=row)).status_code == 409
    assert not state.controllers


async def test_equal_generation_missing_membership_is_not_proof(sync_bus, scripted_session_factory):
    client, snapshot = sync_bus
    assert (await client.post("/config/sync", json=snapshot)).json()["status"] == "synced"
    await cold_restart()
    # Simulate a missing ownership record with an otherwise matching head.
    retirement.release("snap-b")
    before = list(scripted_session_factory.events)
    replay = await client.post("/config/sync", json=snapshot)
    assert replay.json()["status"] == "stale_ignored"
    assert scripted_session_factory.events == before
    newer = await client.post("/config/sync", json={**snapshot, "generation": 13})
    assert newer.json()["status"] == "synced"


async def test_failed_evidence_write_is_not_acknowledged(sync_bus, monkeypatch):
    client, snapshot = sync_bus
    assert (await client.post("/config/sync", json=snapshot)).json()["status"] == "synced"

    def fail(_evidence):
        raise RuntimeError("private write failure")

    newer = {**snapshot, "generation": 13}
    with monkeypatch.context() as env:
        env.setattr(retirement.SnapshotEvidence, "commit", fail)
        error = await client.post("/config/sync", json=newer)
        assert error.status_code == 409 and "private" not in error.text
        assert state.config_sync.get_current_generation() == 12
    retry = await client.post("/config/sync", json=newer)
    assert retry.json()["status"] == "synced" and retry.json()["generation"] == 13


@pytest.mark.parametrize("mutation", ["alias", "duplicate", "generation"])
async def test_invalid_evidence_cannot_reach_hardware(sync_bus, scripted_session_factory, mutation):
    client, snapshot = sync_bus
    before = list(scripted_session_factory.events)
    if mutation == "alias":
        snapshot["configs"][0].update(config_id="snap-a", configId="snap-b")
    elif mutation == "duplicate":
        snapshot["configs"].append(snapshot["configs"][0])
    else:
        snapshot["generation"] = 2**63
    response = await client.post("/config/sync", json=snapshot)
    assert response.status_code in (409, 422)
    assert scripted_session_factory.events == before


async def test_snapshot_invalidated_during_previous_close_discards_probe(
    sync_bus, monkeypatch, scripted_session_factory,
):
    client, snapshot = sync_bus
    owner = state.get_controller("snap-b")
    entered, release = asyncio.Event(), asyncio.Event()
    close = owner.session.close

    async def delayed_close():
        entered.set()
        await release.wait()
        await close()

    monkeypatch.setattr(owner.session, "close", delayed_close)
    snapshot["configs"] = snapshot["configs"][1:]
    snapshot["configs"][0]["baud_rate"] = 38400
    sync = asyncio.create_task(client.post("/config/sync", json=snapshot))
    await asyncio.wait_for(entered.wait(), 2)
    candidate = scripted_session_factory.sessions[-1]
    try:
        assert (await client.post("/deconfigure/snap-c")).json()["removed"]
    finally:
        release.set()
        result = await sync
    assert result.json()["status"] == "stale_ignored"
    assert not candidate.opened and candidate.close_calls == 1
    assert "snap-b" not in state._candidates
    assert "snap-b" not in result.json()["active_config_ids"]
    assert "snap-b" not in state.controllers and state.registry.get("snap-b") is None
    # A freshly authorized parent registration must not be stuck behind a closed owner.
    parent = {**snapshot["configs"][0], "container_id": "parent"}
    assert (await client.post("/config", json=parent)).status_code == 200


@pytest.mark.parametrize("response", [[], None, "unscoped", "retired"])
async def test_restart_never_opens_mounted_bus(sync_bus, tmp_path, scripted_session_factory, response):
    client, snapshot = sync_bus
    row = snapshot["configs"][1]
    assert (await client.post("/deconfigure/snap-b")).json()["removed"]
    (tmp_path / "snapshot.json").write_text(json.dumps({**snapshot, "configs": [row]}))
    state.snapshot_fence.__init__()
    before = list(scripted_session_factory.events)

    def fetch(_request):
        if response is None:
            raise httpx.ConnectError("offline")
        if response == "retired":
            return httpx.Response(200, json=[{"container_id": "bus", "config_data": row}])
        return httpx.Response(200, json=[{"config_data": row}] if response else [])

    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as core:
        await lifecycle.startup_sync(state.runtime, core)
    expected = [("close", "snap-c")] if response == [] else []
    assert scripted_session_factory.events == before + expected
    assert state.registry.get("snap-b") is None


async def test_absent_remove_after_restart_also_fences_replay(sync_bus, scripted_session_factory):
    client, snapshot = sync_bus
    assert (await client.post("/config/sync", json=snapshot)).json()["status"] == "synced"
    await state.shutdown_controllers()
    for key in list(state.registry.ids()):
        state.registry.remove(key)
    state.config_sync.process_state.current_generation = None
    state.snapshot_fence.__init__()
    assert (await client.post("/deconfigure/snap-b")).json()["removed"] is False
    before = list(scripted_session_factory.events)
    assert (await client.post("/config/sync", json=snapshot)).json()["status"] == "stale_ignored"
    assert scripted_session_factory.events == before
    assert (await client.post("/config/sync", json={**snapshot, "generation": 13})).json()["status"] == "synced"


async def test_restart_rejects_retired_snapshot_until_newer_generation(
    sync_bus, scripted_session_factory,
):
    client, snapshot = sync_bus
    assert (await client.post("/config/sync", json=snapshot)).json()["status"] == "synced"
    assert (await client.post("/deconfigure/snap-b")).json()["removed"]
    await state.shutdown_controllers()
    for key in list(state.registry.ids()):
        state.registry.remove(key)
    state.config_sync.process_state.current_generation = None
    state.snapshot_fence.__init__()
    before = list(scripted_session_factory.events)
    for generation in (None, 11, 12):
        replay = await client.post("/config/sync", json={**snapshot, "generation": generation})
        assert replay.json()["status"] == "stale_ignored"
    assert scripted_session_factory.events == before
    newer = await client.post("/config/sync", json={**snapshot, "generation": 13})
    assert newer.json()["status"] == "synced"


async def test_authoritative_empty_only_retires_own_scope(sync_bus, sidecar_config):
    client, _ = sync_bus
    assert (await client.post("/deconfigure/snap-c")).json()["removed"]
    config = sidecar_config("snap-c", container_id="parent")
    assert (await client.post("/config", json=config.model_dump(mode="json"))).status_code == 200
    for response in (httpx.Response(503), httpx.Response(200, json=[])):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as core:
            await lifecycle.startup_sync(state.runtime, core)
        assert ("snap-b" in state.controllers) == (response.status_code == 503)
        assert state.get_controller("snap-c").session.opened


async def test_unavailable_retirement_journal_cannot_confirm_removal_or_probe(
    sync_bus, tmp_path, monkeypatch, scripted_session_factory,
):
    client, snapshot = sync_bus
    owner = state.get_controller("snap-b")
    before = list(scripted_session_factory.events)
    with monkeypatch.context() as env:
        env.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "missing" / "actions.sqlite"))
        failure = await client.post("/deconfigure/snap-b")
        assert failure.status_code == 409 and "missing" not in failure.text
        assert state.controllers["snap-b"] is owner and owner.retiring
        assert (await client.post("/config/sync", json=snapshot)).status_code == 409
        assert scripted_session_factory.events == before
    assert (await client.post("/deconfigure/snap-b")).json()["removed"] is True
    assert owner.session.close_calls == 1


@pytest.mark.parametrize("retry_close", [False, True])
async def test_remove_during_earlier_probe_fences_later_snapshot_rows(
    sync_bus, monkeypatch, scripted_session_factory, retry_close,
):
    client, snapshot = sync_bus
    entered, release = asyncio.Event(), asyncio.Event()

    def delayed_factory(config):
        session = scripted_session_factory(config)
        if config.id == "snap-a":
            original = session.open

            async def delayed_open():
                entered.set()
                await release.wait()
                await original()

            session.open = delayed_open
        return session

    monkeypatch.setattr(state, "session_factory", delayed_factory)
    sync = asyncio.create_task(client.post("/config/sync", json=snapshot))
    await asyncio.wait_for(entered.wait(), 2)
    try:
        sibling = state.get_controller("snap-c")
        assert (await asyncio.wait_for(sibling.refresh_point("value"), 1))["quality"] == "good"
        owner = state.get_controller("snap-b")
        if retry_close:
            owner.session.close_error = OSError("busy")
        removed = await asyncio.wait_for(client.post("/deconfigure/snap-b"), 2)
        if retry_close:
            assert removed.status_code == 409
            assert state.controllers["snap-b"] is owner
        else:
            assert removed.json()["removed"] is True
            assert state.registry.get("snap-b") is None
    finally:
        release.set()
        result = await sync
    if retry_close:
        owner.session.close_error = None
        assert (await client.post("/deconfigure/snap-b")).json()["removed"] is True
    assert "snap-b" not in state.controllers and state.registry.get("snap-b") is None
    assert "snap-a" not in state.controllers
    assert result.json()["status"] == "stale_ignored"
    assert state.get_controller("snap-c") is sibling
    before = list(scripted_session_factory.events)
    replay = await client.post("/config/sync", json=snapshot)
    assert replay.json()["status"] == "stale_ignored"
    assert scripted_session_factory.events == before


async def test_same_generation_replay_after_close_retry_requires_newer_snapshot(
    sync_bus, scripted_session_factory,
):
    client, snapshot = sync_bus
    assert (await client.post("/config/sync", json=snapshot)).json()["status"] == "synced"
    owner = state.get_controller("snap-b")
    owner.session.close_error = OSError("busy")
    assert (await client.post("/deconfigure/snap-b")).status_code == 409
    owner.session.close_error = None
    assert (await client.post("/deconfigure/snap-b")).json()["removed"] is True
    before = list(scripted_session_factory.events)
    replay = await client.post("/config/sync", json=snapshot)
    assert replay.json()["status"] == "stale_ignored"
    assert "snap-b" not in replay.json()["active_config_ids"]
    assert scripted_session_factory.events == before
    without_b = [row for row in snapshot["configs"] if row["id"] != "snap-b"]
    confirmed = await client.post(
        "/config/sync", json={**snapshot, "generation": 13, "configs": without_b}
    )
    assert confirmed.json()["status"] == "synced"
    conflict = await client.post("/config/sync", json={**snapshot, "generation": 13})
    assert conflict.json()["status"] == "stale_ignored"
    newer = await client.post("/config/sync", json={**snapshot, "generation": 14})
    assert newer.json()["status"] == "synced"
    assert state.get_controller("snap-b") is not owner


async def test_late_unversioned_restore_cannot_undo_explicit_remove(sync_bus):
    client, snapshot = sync_bus

    async def fetch(_request):
        assert (await client.post("/deconfigure/snap-b")).json()["removed"] is True
        return httpx.Response(200, json=[
            {"container_id": "bus", "config_data": row} for row in snapshot["configs"]
        ])

    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as core:
        await lifecycle.startup_sync(state.runtime, core)
    assert "snap-b" not in state.controllers and state.registry.get("snap-b") is None


async def test_snapshot_waiter_rechecks_generation_after_blocked_removal(
    sync_bus, monkeypatch, scripted_session_factory,
):
    client, snapshot = sync_bus
    owner = state.get_controller("snap-b")
    entered, release = asyncio.Event(), asyncio.Event()
    close = owner.session.close

    async def delayed_close():
        entered.set()
        await release.wait()
        await close()

    monkeypatch.setattr(owner.session, "close", delayed_close)
    newer = {**snapshot, "generation": 13, "configs": snapshot["configs"][2:]}
    sync = asyncio.create_task(client.post("/config/sync", json=newer))
    await asyncio.wait_for(entered.wait(), 2)
    older = asyncio.create_task(client.post("/config/sync", json=snapshot))
    try:
        await asyncio.sleep(0)
        assert not older.done()
    finally:
        release.set()
        first, second = await asyncio.gather(sync, older)
    assert first.json()["status"] == "synced"
    assert second.json()["status"] == "stale_ignored"
    assert second.json()["generation"] == 13
    assert state.registry.ids() == ["snap-c"]
    assert ("open", "snap-a") not in scripted_session_factory.events
