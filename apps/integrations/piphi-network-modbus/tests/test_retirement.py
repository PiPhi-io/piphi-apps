import asyncio
import json
import os
import sqlite3
from copy import deepcopy
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from piphi_network_modbus import state
from piphi_network_modbus.lifecycle import startup_sync
from piphi_network_modbus.main import app
from piphi_network_modbus.schemas import DeviceConfig

pytestmark = pytest.mark.anyio
OWNER = "secured-container"
INSTALL = "00000000-0000-4000-8000-000000000001"
SERIAL = {
    "id": "retired", "host": "serial", "transport": "rtu_sidecar",
    "serial_port": "/dev/serial/by-id/test", "writes_enabled": True,
    "points": [{"id": "coil", "name": "Coil", "unit_id": 1, "area": "coil",
                "address": 0, "data_type": "bool", "writable": True}],
}
SIBLING = {"id": "sibling", "host": "127.0.0.1"}


@pytest.fixture
async def rig(monkeypatch, tmp_path, core_headers):
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALL)
    monkeypatch.setattr(state, "_removal_holds", set())
    monkeypatch.setattr(state.registry, "recent_events", [])
    monkeypatch.setattr(state.config_sync.process_state, "current_generation", 8)
    path = tmp_path / "mounted.json"
    path.write_text(json.dumps({"container_id": OWNER, "generation": 99, "configs": [SERIAL]}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(path))
    peer = SimpleNamespace(
        configure=AsyncMock(return_value={"status": "configured", "config_id": "retired"}),
        deconfigure=AsyncMock(),
        snapshot=AsyncMock(return_value={"connected": True, "points": []}),
    )
    monkeypatch.setattr(state, "sidecar_client_factory", lambda: peer)
    monkeypatch.setattr(state, "tcp_client_factory", lambda *a, **kw: pytest.fail("TCP probe"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                base_url="http://parent", headers=core_headers) as core:
        yield peer, core
    for key in ("retired", "sibling", "slow"):
        state.registry.remove(key)
        for cache in (state.sidecar_clients, state.sidecar_replay, state.point_models, state.composite_models):
            cache.pop(key, None)


async def inventory(rows):
    def reply(request):
        assert request.headers["X-Container-Id"] == OWNER
        assert request.headers["X-PiPhi-Integration-Token"] == "secured-token"
        if rows is None:
            raise httpx.ConnectError("offline")
        return httpx.Response(200, json=rows)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        await startup_sync(state.runtime, client)


def restart():
    state._removal_holds.clear()
    state.config_sync.process_state.current_generation = None


@pytest.mark.parametrize("rows", [
    None, {}, [{"config_data": SIBLING}, {}], [{"config_data": {"id": "broken"}}],
    [{"config_data": SIBLING}] * 2, [{"integration_id": "other", "config_data": SIBLING}],
    [{"config_id": "wrong", "config_data": SIBLING}],
    [{"active": False, "config_data": SIBLING}],
    [{"config_data": {**SIBLING, "configId": "wrong"}}],
])
async def test_untrusted_inventory_never_probes_mount_or_removes_active(rig, rows):
    peer, _ = rig
    await state.apply_config(DeviceConfig.model_validate(SIBLING))
    before = state.registry.get("sibling")
    await inventory(rows)
    peer.configure.assert_not_awaited()
    assert state.registry.get("sibling") is before


async def test_empty_inventory_is_authoritative_without_mount_probe(rig):
    peer, _ = rig
    await state.apply_config(DeviceConfig.model_validate(SIBLING))
    await inventory([])
    assert state.registry.get("sibling") is state.registry.get("retired") is None
    peer.configure.assert_not_awaited()


async def test_foreign_inventory_cannot_retry_pending_and_valid_omission_is_isolated(rig):
    peer, _ = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    peer.deconfigure.side_effect = state.SidecarError("offline")
    with pytest.raises(HTTPException):
        await state.remove_config("retired")
    restart()
    await inventory([{"config_id": "wrong", "config_data": SIBLING}])
    assert peer.deconfigure.await_count == 1 and state.registry.get("sibling") is None
    await inventory([{"config_data": SIBLING}])
    assert peer.deconfigure.await_count == 2 and state.registry.get("sibling")
    peer.deconfigure.side_effect = None
    await inventory([])
    assert peer.deconfigure.await_count == 3
    assert not await state.remove_config("retired")
    assert state.registry.get("sibling") is None


async def test_failed_initial_serial_probe_rollback_is_retryable(rig):
    peer, core = rig
    peer.snapshot.return_value = {"connected": False}
    peer.deconfigure.side_effect = state.SidecarError("lost")
    assert (await core.post("/config", json=SERIAL)).status_code in {409, 503}
    restart()
    peer.snapshot.return_value = {"connected": True, "points": []}
    await inventory([{"config_data": SERIAL}])
    assert peer.configure.await_count == 1
    peer.deconfigure.side_effect = None
    assert await state.remove_config("retired")
    assert peer.deconfigure.await_count == 2


async def test_startup_rechecks_retirement_after_inventory_wait(rig):
    peer, _ = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))

    async def reply(request):
        assert await state.remove_config("retired")
        return httpx.Response(200, json=[{"config_data": SERIAL}, {"config_data": SIBLING}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
        await startup_sync(state.runtime, client)
    assert peer.configure.await_count == 1 and state.registry.get("retired") is None
    assert state.registry.get("sibling")


@pytest.mark.parametrize("generation", [None, 7, 8])
async def test_completed_cleanup_fences_restore_and_stale_sync_then_explicit_readd(rig, generation):
    peer, core = rig
    assert (await core.post("/config", json=SERIAL)).status_code == 200
    assert (await core.post("/deconfigure/retired")).json()["removed"]
    restart()
    await inventory([{"config_data": SERIAL}, {"config_data": SIBLING}])
    assert state.registry.get("retired") is None and state.registry.get("sibling")
    result = await core.post("/config/sync", json={
        "container_id": OWNER, "configs": [SIBLING, SERIAL], "generation": generation,
    })
    assert result.status_code == 409 or "retired" not in result.json()["applied"]
    assert peer.configure.await_count == 1 and state.registry.get("retired") is None
    assert (await core.post("/config", json=SERIAL)).status_code == 200
    assert peer.configure.await_count == 2


async def test_newer_live_generation_can_readd_after_snapshot_retirement(rig):
    peer, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    snapshot = {"container_id": OWNER, "generation": 12, "configs": []}
    assert (await core.post("/config/sync", json=snapshot)).json()["removed"] == ["retired"]
    restart()
    snapshot["configs"] = [SERIAL]
    await core.post("/config/sync", json=snapshot)
    assert peer.configure.await_count == 1
    snapshot["generation"] = 13
    assert (await core.post("/config/sync", json=snapshot)).json()["applied"] == ["retired"]
    assert peer.configure.await_count == 2


async def test_multi_target_sync_cannot_cross_a_later_retirement(rig):
    peer, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause(payload):
        if payload["id"] == "slow":
            entered.set()
            await release.wait()
        return {"status": "configured", "config_id": payload["id"]}

    peer.configure.side_effect = pause
    snapshot = {"container_id": OWNER, "generation": 15, "configs": [
        {**SERIAL, "id": "slow", "serial_port": "/dev/serial/by-id/other"}, SERIAL,
    ]}
    task = asyncio.create_task(core.post("/config/sync", json=snapshot))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert await state.remove_config("retired")
    finally:
        release.set()
        result = await task
    assert result.status_code == 409 or "retired" not in result.json()["applied"]
    assert state.registry.get("retired") is None and state.registry.get("slow")
    await core.post("/config/sync", json=snapshot)
    assert state.registry.get("retired") is None


@pytest.mark.parametrize("profile", [False, True])
async def test_serial_to_tcp_requires_explicit_retirement(rig, profile):
    peer, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    previous = state.registry.get("retired")
    replacement = {"id": "retired", "host": "127.0.0.1"}
    if profile:
        replacement["points"] = SERIAL["points"]
    result = await core.post("/config", json=replacement)
    assert result.status_code == 409
    assert state.registry.get("retired") is previous and state.sidecar_clients["retired"] is peer
    peer.deconfigure.assert_not_awaited()
    assert await state.remove_config("retired")
    peer.deconfigure.assert_awaited_once_with("retired")


async def test_installed_identity_cannot_consume_foreign_retry(rig, monkeypatch):
    peer, _ = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    peer.deconfigure.side_effect = state.SidecarError("offline")
    with pytest.raises(HTTPException):
        await state.remove_config("retired")
    restart()
    peer.deconfigure.side_effect = None
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALL[:-1] + "2")
    with pytest.raises(HTTPException):
        await state.remove_config("retired")
    assert peer.deconfigure.await_count == 1
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALL)
    assert await state.remove_config("retired")


@pytest.mark.parametrize("cold", [False, True])
async def test_failed_insert_has_independent_restart_hold(rig, cold):
    peer, _ = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    if cold:
        cold_restart()
    path = Path(os.environ["PIPHI_MODBUS_PULSE_JOURNAL_PATH"])
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS serial_removals_v1(config_id TEXT PRIMARY KEY, owner, profile, attempt, target)")
        db.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON serial_removals_v1 "
                   "BEGIN SELECT RAISE(ABORT, 'disk failure'); END")
    with pytest.raises(HTTPException):
        await state.remove_config("retired")
    peer.deconfigure.assert_not_called()
    cold_restart()
    assert "retired" in state.removal_journal.pending()
    await inventory([{"config_data": SERIAL}, {"config_data": SIBLING}])
    assert state.registry.get("retired") is None and state.registry.get("sibling")
    assert peer.configure.await_count == 1
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DROP TRIGGER fail_insert")
    assert await state.remove_config("retired")
    peer.deconfigure.assert_awaited_once_with("retired")


def cold_restart():
    restart()
    for key in ("retired", "sibling"):
        state.registry.remove(key)
        for cache in (state.sidecar_clients, state.sidecar_replay, state.point_models,
                      state.composite_models, state.tcp_clients):
            cache.pop(key, None)


def sql(statement):
    with closing(sqlite3.connect(os.environ["PIPHI_MODBUS_PULSE_JOURNAL_PATH"])) as db, db:
        db.execute(statement)


async def sync(core, generation, *configs):
    return await core.post("/config/sync", json={
        "container_id": OWNER, "generation": generation, "configs": list(configs),
    })


@pytest.mark.parametrize("startup", [False, True])
async def test_new_target_cannot_dispatch_after_newer_omission(rig, monkeypatch, startup):
    peer, core = rig
    entered, release = asyncio.Event(), asyncio.Event()
    order = []

    async def pause(*args):
        entered.set()
        await release.wait()
        return SimpleNamespace(value=4)

    async def fetch(request):
        await pause()
        return httpx.Response(200, json=[{"config_data": SERIAL}])

    async def configure(payload):
        order.append("dispatch")
        return {"status": "configured", "config_id": "retired"}

    async def newer():
        result = await sync(core, 13)
        order.append("ack")
        return result

    peer.configure.side_effect = configure
    monkeypatch.setattr(state, "read_holding_register", pause)
    async with httpx.AsyncClient(transport=httpx.MockTransport(fetch)) as client:
        old = asyncio.create_task(startup_sync(state.runtime, client) if startup else
                                  sync(core, 12, {**SIBLING, "register_address": 3}, SERIAL))
        await asyncio.wait_for(entered.wait(), 2)
        new = asyncio.create_task(newer())
        try:
            await asyncio.wait({new}, timeout=0.1)
            direct = DeviceConfig.model_validate({**SIBLING, "id": "slow"})
            await asyncio.wait_for(state.apply_config(direct), 1)
            assert await asyncio.wait_for(state.remove_config("slow"), 1)
        finally:
            release.set()
            _, result = await asyncio.gather(old, new)
    assert order == ["dispatch", "ack"]
    assert result.json()["removed"].count("retired") == 1
    assert state.config_sync.process_state.current_generation == 13
    assert state.registry.get("retired") is None


@pytest.mark.parametrize("generation", [12, 13, None])
@pytest.mark.parametrize("cold", [False, True])
async def test_committed_inventory_cannot_replay_unknown_id(rig, generation, cold):
    peer, core = rig
    assert (await sync(core, 13)).status_code == 200
    if cold:
        cold_restart()
    result = await sync(core, generation, SERIAL)
    assert result.json()["applied"] == []
    assert result.json()["generation"] == 13
    peer.configure.assert_not_called()
    assert (await sync(core, 14, SERIAL)).json()["applied"] == ["retired"]


async def test_identical_generation_does_not_repeat_provider_call(rig):
    peer, core = rig
    assert (await sync(core, 12, SERIAL)).json()["applied"] == ["retired"]
    assert (await sync(core, 12, SERIAL)).json()["applied"] == ["retired"]
    assert peer.configure.await_count == 1


def reviewed(*configs):
    return {
        "schema_version": 1, "container_id": OWNER, "integration_id": INSTALL,
        "driver_pid": 9, "reason": "rehydrate", "generation": 12,
        "updated_at": "2026-12-18T00:00:00+00:00", "deleted_config_ids": ["old"],
        "config_hash": "sha256:" + "a" * 64,
        "configs": [{**item, "config_id": item["id"], "container_id": OWNER,
                     "integration_id": INSTALL} for item in configs],
    }


@pytest.mark.parametrize("configs", [[], [SERIAL, SIBLING]])
async def test_lost_ack_reports_exact_core_membership_without_effects(rig, configs):
    peer, core = rig
    payload = reviewed(*configs)
    ids = [item["id"] for item in configs]
    assert (await core.post("/config/sync", json=payload)).json()["applied"] == ids
    events = list(state.registry.recent_events)
    for _ in range(2):
        ack = (await core.post("/config/sync", json=payload)).json()
        assert ack["status"] == "synced" and ack["generation"] == 12
        assert ack["container_id"] == OWNER and ack["removed"] == []
        assert ack["applied"] == ids and sorted(ack["active_config_ids"]) == sorted(ids)
        assert ack["metadata"]["applied_count"] == len(ids)
        assert ack["metadata"]["removed_count"] == 0
        assert ack["metadata"]["current_generation"] == 12
        assert not ack["metadata"].get("stale_generation_ignored")
    assert state.registry.recent_events == events
    assert peer.configure.await_count == peer.snapshot.await_count == int(bool(configs))
    peer.deconfigure.assert_not_called()
    cold_restart()
    for _ in range(2):
        assert (await core.post("/config/sync", json=payload)).json()["status"] == "stale_ignored"


@pytest.mark.parametrize("change", [
    "profile", "membership", "pending", "fenced", "client", "omission", "hash",
    "deleted", "services", "profile_and_request", "missing_proof", "binding",
])
async def test_equal_generation_requires_durable_and_current_evidence(rig, change):
    peer, core = rig
    payload = reviewed(SERIAL)
    assert (await core.post("/config/sync", json=payload)).json()["status"] == "synced"
    if change == "profile":
        state.registry.get("retired")["config"]["poll_interval_seconds"] = 99
    elif change == "membership":
        await state.apply_config(DeviceConfig.model_validate(SIBLING))
    elif change == "pending":
        state._removal_holds.add("sibling")
    elif change == "fenced":
        sql("UPDATE serial_fences_v1 SET authorized_profile=NULL")
    elif change == "client":
        state.sidecar_clients.pop("retired")
    elif change == "omission":
        payload["configs"] = []
    elif change == "hash":
        payload["config_hash"] = "sha256:" + "b" * 64
    elif change == "deleted":
        payload["deleted_config_ids"] = []
    elif change == "services":
        payload["services"] = {"other": {}}
    elif change == "profile_and_request":
        payload["configs"][0]["poll_interval_seconds"] = 77
        await state.apply_config(DeviceConfig.model_validate(payload["configs"][0]))
    elif change == "missing_proof":
        sql("DELETE FROM snapshot_generation_v1")
    elif change == "binding":
        peer.base_url = "http://replacement"
    before = peer.configure.await_count
    ack = (await core.post("/config/sync", json=payload)).json()
    assert ack["status"] == "stale_ignored" and not ack["applied"]
    assert peer.configure.await_count == before
    peer.deconfigure.assert_not_called()


async def test_legacy_floor_cannot_be_upgraded_by_replay(rig):
    _, core = rig
    sql("CREATE TABLE snapshot_generation_v1(owner TEXT PRIMARY KEY, generation INTEGER NOT NULL)")
    with closing(sqlite3.connect(os.environ["PIPHI_MODBUS_PULSE_JOURNAL_PATH"])) as db, db:
        db.execute("INSERT INTO snapshot_generation_v1 VALUES (?,12)", (state.removal_journal.owner_key(),))
    await state.apply_config(DeviceConfig.model_validate(SIBLING))
    assert (await sync(core, 12, SIBLING)).json()["status"] == "stale_ignored"
    for _ in range(2):
        assert (await sync(core, 13, SIBLING)).json()["status"] == "synced"


async def test_cold_ack_requires_verified_core_restoration(rig):
    peer, core = rig
    payload = reviewed(SERIAL, SIBLING)
    assert (await core.post("/config/sync", json=payload)).json()["status"] == "synced"
    cold_restart()
    await inventory(None)
    assert (await core.post("/config/sync", json=payload)).json()["status"] == "stale_ignored"
    await inventory([{"config_data": row} for row in payload["configs"]])
    assert peer.configure.await_count == 2
    ack = (await core.post("/config/sync", json=payload)).json()
    assert ack["status"] == "synced" and ack["applied"] == ["retired", "sibling"]
    assert peer.configure.await_count == peer.snapshot.await_count == 2


def core_delivery(*, saved_device=True):
    # Core builds live delivery from saved data + service discovery. The
    # authenticated pull returns database rows with the identity envelope.
    service = "piphi-modbus-rtu-sidecar"
    bindings = {service: {
        "id": service, "kind": "platform_service", "required": True, "shared": True,
        "provider_container_id": "00000000-0000-4000-8000-000000000002",
        "provider_integration_id": "00000000-0000-4000-8000-000000000003",
        "provider_runtime": "docker", "scheme": "http", "status": "available",
        "runtime_host": service, "runtime_port": 4212, "runtime_url": f"http://{service}:4212",
    }}
    push = reviewed(SERIAL, SIBLING)
    rows = []
    for config in push["configs"]:
        if saved_device:
            config["device_id"] = "device-" + config["id"]
        rows.append({"config_id": config["id"], "container_id": OWNER, "integration_id": INSTALL,
                     "active": True, "config_data": deepcopy(config), "runtime_delivery": {}})
        config.setdefault("device_id", config["id"])
    for obj in [push, *push["configs"]]:
        obj.update(services=deepcopy(bindings), service_bindings=deepcopy(bindings))
    return push, rows


@pytest.mark.parametrize("saved_device", [True, False])
async def test_core_live_bindings_absent_from_pull_allow_only_exact_cold_ack(rig, saved_device):
    peer, core = rig
    push, rows = core_delivery(saved_device=saved_device)
    assert (await core.post("/config/sync", json=push)).json()["applied"] == ["retired", "sibling"]
    cold_restart()
    await inventory(rows)
    ack = (await core.post("/config/sync", json=push)).json()
    assert ack["status"] == "synced" and ack["applied"] == ["retired", "sibling"]
    for index in [None, 0, 1]:
        for name in ["services", "service_bindings"]:
            changed = deepcopy(push)
            obj = changed if index is None else changed["configs"][index]
            obj[name]["piphi-modbus-rtu-sidecar"]["runtime_url"] = "http://changed.invalid"
            assert (await core.post("/config/sync", json=changed)).json()["status"] == "stale_ignored"
    # Even a consistently modified discovery envelope must fail the full
    # push digest before the narrower effective-profile comparison.
    changed = deepcopy(push)
    for obj in [changed, *changed["configs"]]:
        for name in ["services", "service_bindings"]:
            obj[name]["piphi-modbus-rtu-sidecar"]["provider_container_id"] = "different"
    assert (await core.post("/config/sync", json=changed)).json()["status"] == "stale_ignored"
    assert peer.configure.await_count == peer.snapshot.await_count == 2
    peer.deconfigure.assert_not_called()
    for call in peer.configure.await_args_list:
        assert not {"services", "service_bindings"}.intersection(call.args[0])
        assert call.args[0]["serial_port"] == SERIAL["serial_port"]


@pytest.mark.parametrize("field,value", [
    ("device_id", "different"), ("integration_id", "different"), ("container_id", "different"),
    ("host", "changed"), ("serial_port", "/dev/serial/by-id/changed"),
    ("service_name", "changed"), ("base_url", "http://changed.invalid"),
    ("service_bindings", {"different": {}}), ("services", {"different": {}}),
    ("other_metadata", {"services": {}}),
])
async def test_pull_mismatch_cannot_borrow_live_binding_proof(rig, field, value):
    peer, core = rig
    push, rows = core_delivery()
    assert (await core.post("/config/sync", json=push)).json()["status"] == "synced"
    cold_restart()
    rows[0]["config_data"][field] = value
    await inventory(rows)
    count = peer.configure.await_count
    assert (await core.post("/config/sync", json=push)).json()["status"] == "stale_ignored"
    assert peer.configure.await_count == count


async def test_unmirrored_binding_is_not_proven_injected_metadata(rig):
    _, core = rig
    push, rows = core_delivery()
    push["configs"][0]["services"]["piphi-modbus-rtu-sidecar"]["runtime_port"] = 9999
    assert (await core.post("/config/sync", json=push)).json()["status"] == "synced"
    cold_restart()
    await inventory(rows)
    assert (await core.post("/config/sync", json=push)).json()["status"] == "stale_ignored"


async def test_failed_register_probe_cannot_verify_cold_retry(rig, monkeypatch):
    _, core = rig
    payload = reviewed({**SIBLING, "register_address": 3})
    read = AsyncMock(return_value=SimpleNamespace(value=42))
    monkeypatch.setattr(state, "read_holding_register", read)
    assert (await core.post("/config/sync", json=payload)).json()["status"] == "synced"
    cold_restart()
    read.side_effect = OSError("offline")
    await inventory([{"config_data": payload["configs"][0]}])
    assert (await core.post("/config/sync", json=payload)).json()["status"] == "stale_ignored"
    assert read.await_count == 2


async def test_snapshot_commit_failure_cannot_ack_or_block_retry(rig):
    _, core = rig
    assert (await sync(core, 12)).status_code == 200
    sql("CREATE TRIGGER fail_snapshot BEFORE UPDATE ON snapshot_generation_v1 "
        "BEGIN SELECT RAISE(ABORT, 'disk failure'); END")
    assert (await sync(core, 13)).status_code == 503
    assert state.config_sync.process_state.current_generation == 12
    sql("DROP TRIGGER fail_snapshot")
    assert (await sync(core, 13)).json()["status"] == "synced"
    cold_restart()
    assert (await sync(core, 13, SERIAL)).json()["status"] == "stale_ignored"


@pytest.mark.parametrize("cold", [False, True])
async def test_omission_is_a_durable_generation_decision(rig, cold):
    peer, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    assert (await sync(core, 12)).json()["removed"] == ["retired"]
    assert (await sync(core, 13, SIBLING)).json()["applied"] == ["sibling"]
    if cold:
        cold_restart()
    replay = await sync(core, 13, SERIAL, SIBLING)
    # The whole generation is already committed, including the sibling.
    assert replay.json()["status"] == "stale_ignored"
    assert replay.json()["applied"] == []
    assert state.registry.get("retired") is None and peer.configure.await_count == 1
    assert (await sync(core, 14, SERIAL, SIBLING)).json()["applied"] == ["retired", "sibling"]
    assert peer.configure.await_count == 2


async def test_failed_omission_commit_is_not_acknowledged(rig):
    _, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    await sync(core, 12)
    sql("CREATE TRIGGER fail_floor BEFORE UPDATE ON serial_fences_v1 "
        "WHEN NEW.generation=13 BEGIN SELECT RAISE(ABORT, 'disk failure'); END")
    assert (await sync(core, 13)).status_code == 503
    assert state.config_sync.process_state.current_generation == 12
    sql("DROP TRIGGER fail_floor")
    assert (await sync(core, 13)).status_code == 200
    cold_restart()
    assert (await sync(core, 13, SERIAL)).json()["applied"] == []


async def test_failed_authorization_never_publishes_or_forgets_remote_effect(rig):
    peer, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    await sync(core, 12)
    sql("CREATE TRIGGER fail_authorize BEFORE UPDATE ON serial_fences_v1 "
        "WHEN NEW.authorized_profile IS NOT NULL BEGIN SELECT RAISE(ABORT, 'disk failure'); END")
    peer.deconfigure.side_effect = state.SidecarError("lost reply")
    response = await sync(core, 13, SERIAL)
    assert response.status_code == 503 and "retired" not in response.json().get("applied", [])
    assert state.registry.get("retired") is None
    assert "retired" not in state.sidecar_clients
    assert state.registry.recent_events[-1]["event_type"] == "runtime.config.removed"
    cold_restart()
    await inventory([{"config_data": SERIAL}, {"config_data": SIBLING}])
    assert state.registry.get("retired") is None and state.registry.get("sibling")
    assert (await core.post("/deconfigure/retired")).status_code == 503
    sql("DROP TRIGGER fail_authorize")
    peer.deconfigure.side_effect = None
    assert (await core.post("/deconfigure/retired")).json()["removed"]
    assert (await sync(core, 14, SERIAL)).json()["applied"] == ["retired"]


async def test_activation_durable_before_first_remote_effect_and_cold_cleanup(rig):
    peer, core = rig
    async def inspect(_payload):
        assert "retired" in state.removal_journal.pending()
        assert state.registry.get("retired") is None
        return {"status": "configured", "config_id": _payload["id"]}
    peer.configure.side_effect = inspect
    assert (await core.post("/config", json=SERIAL)).status_code == 200
    cold_restart()
    peer.deconfigure.side_effect = state.SidecarError("unavailable")
    assert (await core.post("/deconfigure/retired")).status_code == 503
    peer.deconfigure.side_effect = None
    assert (await core.post("/deconfigure/retired")).json()["removed"]
    assert peer.deconfigure.await_count == 2


async def test_provider_failure_never_authorizes_profile(rig):
    peer, core = rig
    peer.configure.side_effect = state.SidecarError("uncertain activation")
    peer.deconfigure.side_effect = state.SidecarError("unavailable")
    assert (await core.post("/config", json=SERIAL)).status_code in {409, 503}
    cold_restart()
    peer.configure.side_effect = None
    await inventory([{"config_data": SERIAL}])
    assert peer.configure.await_count == 1 and state.registry.get("retired") is None
    peer.deconfigure.side_effect = None
    assert await state.remove_config("retired")
    assert (await core.post("/config", json=SERIAL)).status_code == 200


@pytest.mark.parametrize("cold_delete", [False, True])
async def test_serial_to_authorized_tcp_to_removed_cannot_restore_tcp(rig, cold_delete):
    peer, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    await sync(core, 12)
    tcp = {**SIBLING, "id": "retired"}
    assert (await sync(core, 13, tcp)).json()["applied"] == ["retired"]
    if cold_delete:
        cold_restart()
    assert (await sync(core, 14)).json()["removed"] == ["retired"]
    cold_restart()
    await inventory([{"config_data": tcp}, {"config_data": SIBLING}])
    assert state.registry.get("retired") is None and state.registry.get("sibling")
    assert (await sync(core, 14, tcp)).json()["applied"] == []
    assert peer.deconfigure.await_count == 1
    assert (await sync(core, 15, tcp)).json()["applied"] == ["retired"]


async def test_alias_cannot_report_a_fenced_id_as_applied(rig):
    _, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    await sync(core, 12)
    response = await sync(core, 13, {**SIBLING, "id": "retired", "config_id": "sibling"})
    assert response.status_code == 409 or response.json()["applied"] == ["sibling"]
    assert state.registry.get("retired") is None


async def test_applied_receipt_excludes_target_retired_while_later_sibling_awaited(rig):
    peer, core = rig
    async def configure(payload):
        if payload["id"] == "slow":
            assert await state.remove_config("retired")
        return {"status": "configured", "config_id": payload["id"]}

    peer.configure.side_effect = configure
    slow = {**SERIAL, "id": "slow", "serial_port": "/dev/serial/by-id/stop"}
    result = (await sync(core, 12, SERIAL, slow)).json()
    assert result["active_config_ids"] == result["applied"] == ["slow"]
    assert result["metadata"]["applied_count"] == 1


@pytest.mark.parametrize("reply", [
    {"status": "rejected", "config_id": "retired"},
    {"status": "configured", "config_id": "sibling"},
    {"ok": False},
])
async def test_negative_provider_ack_cannot_be_overridden_by_cached_snapshot(rig, reply):
    peer, core = rig
    peer.configure.return_value = reply
    response = await sync(core, 12, SERIAL)
    assert response.status_code in (409, 503)
    assert state.registry.get("retired") is None
    peer.snapshot.assert_not_called()
    cold_restart()
    await inventory([{"config_data": SERIAL}])
    assert peer.configure.await_count == 1


async def test_authorized_legacy_readd_must_probe_before_commit(rig, monkeypatch):
    peer, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    await sync(core, 12)
    read = AsyncMock(side_effect=OSError("offline"))
    monkeypatch.setattr(state, "read_holding_register", read)
    legacy = {**SIBLING, "id": "retired", "register_address": 3}
    assert (await sync(core, 13, legacy)).status_code in (409, 503)
    assert state.registry.get("retired") is None
    cold_restart()
    await inventory([{"config_data": legacy}])
    assert read.await_count == 1 and peer.deconfigure.await_count == 1


async def test_activation_reservation_failure_never_contacts_peer(rig):
    peer, core = rig
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    await sync(core, 12)
    sql("CREATE TRIGGER fail_reserve BEFORE INSERT ON serial_removals_v1 "
        "BEGIN SELECT RAISE(ABORT, 'disk failure'); END")
    assert (await sync(core, 13, SERIAL)).status_code == 503
    assert peer.configure.await_count == peer.deconfigure.await_count == 1
    sql("DROP TRIGGER fail_reserve")
    assert (await sync(core, 13, SERIAL)).json()["applied"] == ["retired"]


async def test_cold_omission_cannot_reverse_same_generation_authorization(rig):
    peer, core = rig
    assert (await sync(core, 12, SERIAL)).json()["applied"] == ["retired"]
    cold_restart()
    for generation in (11, 12):
        result = await sync(core, generation)
        assert result.status_code == 409 or not result.json()["removed"]
    peer.deconfigure.assert_not_awaited()
    assert (await sync(core, 13)).json()["removed"] == ["retired"]
    peer.deconfigure.assert_awaited_once_with("retired")


async def test_live_cleanup_cannot_rebind_durable_target(rig):
    peer, _ = rig
    peer.base_url = "http://original"
    await state.apply_config(DeviceConfig.model_validate(SERIAL))
    peer.base_url = "http://replacement"
    with pytest.raises(HTTPException):
        await state.remove_config("retired")
    peer.deconfigure.assert_not_awaited()
    peer.base_url = "http://original"
    assert await state.remove_config("retired")
