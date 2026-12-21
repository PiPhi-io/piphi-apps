from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import httpx
import pytest
from conftest import FIXTURES, load_device
from wled.models import EffectMetadata

from piphi_network_wled import lifecycle, persistence, state
from piphi_network_wled.main import app
from piphi_network_wled.schemas import DeviceConfig
from piphi_network_wled.wled_client import SafeWLEDClient

MASTER = "wled-aabbccddeeff"
POWER = {
    "config_id": "outcomes",
    "device_id": MASTER,
    "entity_id": f"{MASTER}-segment-0",
    "command": "set_power",
    "args": {"on": False},
}


@pytest.fixture
async def runtime(fake_client, monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "synthetic")
    monkeypatch.setattr(state, "_start_tasks", lambda entry: None)
    monkeypatch.setattr(state, "_ensure_websocket_task", lambda entry: None)
    host = "192.168.1.20"
    fake_client.devices[host] = load_device()
    await state.apply_config(DeviceConfig(id="outcomes", host=host))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://runtime",
            headers={"X-PiPhi-Integration-Token": "synthetic"},
        ) as client:
            yield client, state.registry.get("outcomes")
    finally:
        await state.remove_config("outcomes")


def assert_unknown(response):
    assert response.status_code == 202
    body = response.json()
    assert body["ok"] is False and body["device_confirmed"] is False
    assert body["status"] != "success" and body["retryable"] is False
    assert body["effect_state"] == body["confirmation_status"] == "unknown"
    assert body["delivery_status"] == "ambiguous"


async def cold_restart(entry):
    await state._stop_tasks(entry)
    state.registry.remove("outcomes")
    state.registry.state_snapshots.clear()
    state.persisted_state.clear()
    await state.restore_runtime_state()
    await state.apply_config(DeviceConfig(id="outcomes", host=entry["host"]), restored=True)
    return state.registry.get("outcomes")


async def storage_ready(client):
    return (await client.get("/diagnostics")).json()["diagnostics"]["storage_ready"]


async def test_storage_startup_enrollment_and_recovery(fake_client, monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "synthetic")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "unit")
    monkeypatch.setattr(state.runtime.auth, "container_id", "unit")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "synthetic")
    monkeypatch.setattr(lifecycle, "fetch_core_configs", AsyncMock(return_value=None))
    monkeypatch.setattr(state, "_start_tasks", lambda entry: None)
    monkeypatch.setattr(state, "_ensure_websocket_task", lambda entry: None)
    payload = {"id": "storage", "host": "192.168.1.20"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://runtime",
    ) as client:
        with monkeypatch.context() as patch:
            attempts = []

            def deny(fd):
                attempts.append(threading.get_ident())
                raise PermissionError("private-path")

            patch.setattr(persistence.os, "fsync", deny)
            await lifecycle.startup_sync(state.runtime, None)
            assert attempts and threading.get_ident() not in attempts
            assert (await client.get("/diagnostics")).status_code == 401
            for _ in range(2):
                health = await client.get("/health")
                assert health.status_code == 200 and "storage" not in health.text
            client.headers["X-PiPhi-Integration-Token"] = "synthetic"
            client.headers["X-Container-Id"] = "unit"
            assert await storage_ready(client) is False
            assert len(attempts) == 1
            response = await client.post("/config", json=payload)
            assert response.status_code == 503 and response.json() == {"detail": "storage_unavailable"}
            assert not fake_client.devices and state.registry.get("storage") is None
            assert not list(tmp_path.iterdir())
        try:
            assert (await client.post("/config", json=payload)).status_code == 200
            assert await storage_ready(client) is True
        finally:
            await state.remove_config("storage")


async def test_unkeyed_storage_loss_blocks_even_preflight_and_preserves_history(runtime, monkeypatch, tmp_path):
    client, entry = runtime
    device = entry["client"]
    device.update = AsyncMock(wraps=device.update)
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    original = persistence.os.open

    def deny_create(path, flags, *args, **kwargs):
        if flags & persistence.os.O_CREAT:
            raise PermissionError("private-path")
        return original(path, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(persistence.os, "open", deny_create)
        response = await client.post("/command", json=POWER)
        assert not device.calls and not device.update.await_count
        assert_unknown(response)
        assert "private-path" not in response.text
        assert await storage_ready(client) is False
        assert {f.name: f.read_bytes() for f in tmp_path.iterdir()} == before
    assert (await client.post("/command", json=POWER)).status_code == 200
    assert await storage_ready(client) is True
    assert len(device.calls) == 1


async def test_probe_collision_never_unlinks_another_file(fake_client, monkeypatch, tmp_path):
    other = tmp_path / ".wled-probe-existing"
    other.write_bytes(b"other")
    monkeypatch.setattr(persistence.secrets, "token_hex", lambda _: "existing")
    with pytest.raises(persistence.StorageUnavailable):
        await persistence.transaction(persistence.probe_storage)
    assert other.read_bytes() == b"other" and list(tmp_path.iterdir()) == [other]


async def test_standalone_storage_startup_checks_without_core_or_initialization(fake_client, monkeypatch, tmp_path):
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    monkeypatch.delenv("PIPHI_RUNTIME_MODE", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "synthetic")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "synthetic")
    core = AsyncMock()
    await lifecycle.startup_sync(state.runtime, core)
    assert persistence.storage_ready is True
    assert not list(tmp_path.iterdir()) and not fake_client.devices
    core.get.assert_not_awaited()


@pytest.mark.parametrize("kind", ["invalid", "missing", "prepared", "complete"])
async def test_standalone_validates_without_repair_and_remembers_snapshot(fake_client, monkeypatch, tmp_path, kind):
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    monkeypatch.delenv("PIPHI_RUNTIME_MODE", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "synthetic")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "synthetic")
    path = tmp_path / "state.json"
    marker = tmp_path / "state.json.initialized"
    checksum = hashlib.sha256(b"{}").hexdigest()
    payload = json.dumps({"checksum": checksum, "records": {}, "version": 1}, separators=(",", ":")).encode()
    if kind != "missing":
        path.write_bytes(b"broken" if kind == "invalid" else payload)
    marker.write_bytes(
        b"wled-prepare-v1:absent:" + hashlib.sha256(payload).hexdigest().encode()
        if kind == "prepared" else b"wled-state-v1\n"
    )
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    await lifecycle.startup_sync(state.runtime, AsyncMock())
    assert persistence.storage_ready is (kind in {"prepared", "complete"})
    assert {f.name: f.read_bytes() for f in tmp_path.iterdir()} == before
    if kind in {"prepared", "complete"}:
        marker.unlink()
        path.unlink()
        await lifecycle.startup_sync(state.runtime, AsyncMock())
        assert persistence.storage_ready is False
        with pytest.raises(persistence.StorageUnavailable):
            await state.apply_config(DeviceConfig(id="lost", host="192.168.1.20"))
        assert not list(tmp_path.iterdir()) and not fake_client.devices


async def test_first_commit_guards_only_its_own_storage_even_before_reload(tmp_path, monkeypatch):
    await persistence.transaction(persistence.save_state, {})
    (tmp_path / "state.json").unlink()
    (tmp_path / "state.json.initialized").unlink()
    with monkeypatch.context() as other:
        other.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(tmp_path / "other.json"))
        assert await persistence.transaction(persistence.save_state, {}) == {}
    with pytest.raises(persistence.StorageUnavailable):
        await persistence.transaction(persistence.save_state, {})
    assert {p.name for p in tmp_path.iterdir()} == {"other.json", "other.json.initialized"}


@pytest.mark.parametrize("pending", [False, True])
async def test_lost_pair_cannot_reenroll_or_replay_key(runtime, tmp_path, pending, monkeypatch):
    client, entry = runtime
    device = entry["client"]
    payload = {**POWER, "idempotency_key": "before-loss"}
    if pending:
        device.segment = AsyncMock(side_effect=TimeoutError)
        assert_unknown(await client.post("/command", json=payload))
    else:
        assert (await client.post("/command", json=payload)).status_code == 200
    saved = {f: f.read_bytes() for f in tmp_path.iterdir()}
    assert len(saved) == 2
    for f in saved:
        f.unlink()
    device.update = AsyncMock(wraps=device.update)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(state, "client_factory", lambda _: pytest.fail("contact after storage loss"))
            response = await client.post("/config", json={"id": "outcomes", "host": entry["host"]})
            replay = await client.post("/command", json=payload)
        assert_unknown(replay)
        assert response.status_code == 503 and await storage_ready(client) is False
        assert state.registry.get("outcomes") is entry and not device.update.await_count
        assert not list(tmp_path.iterdir())
        assert (device.segment.await_count if pending else len(device.calls)) == 1
    finally:
        for f, content in saved.items():
            f.write_bytes(content)
    restored = await cold_restart(entry)
    replay = await client.post("/command", json=payload)
    assert replay.status_code == (202 if pending else 200)
    assert not restored["client"].calls


async def test_cancelled_probe_finishes_cleanup_before_next_transaction(fake_client, monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()

    def pause(fd):
        entered.set()
        assert release.wait(3)

    monkeypatch.setattr(persistence.os, "fsync", pause)
    task = asyncio.create_task(persistence.transaction(persistence.probe_storage))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(list(tmp_path.iterdir())) == 1
        queued = asyncio.create_task(persistence.transaction(lambda: list(tmp_path.iterdir())))
        await asyncio.sleep(0)
    finally:
        release.set()
    assert await queued == []


async def test_storage_probe_is_not_a_keyed_reservation_or_refresh(runtime, monkeypatch):
    client, entry = runtime
    with monkeypatch.context() as patch:
        patch.setattr(persistence, "probe_storage", lambda: pytest.fail("extra probe"))
        assert (await client.post("/command", json={**POWER, "command_id": "keyed"})).status_code == 200
        refresh = {**POWER, "command": "refresh", "args": {}, "entity_id": MASTER}
        assert (await client.post("/command", json=refresh)).status_code == 200
        assert len(entry["client"].calls) == 1


async def test_storage_damaged_enrollment_is_sanitized(runtime, tmp_path):
    client, entry = runtime
    path = tmp_path / "state.json"
    original = path.read_bytes()
    path.write_bytes(b"damaged")
    try:
        response = await client.post("/config", json={"id": "outcomes", "host": entry["host"]})
        assert response.status_code == 503 and response.json() == {"detail": "storage_unavailable"}
        assert await storage_ready(client) is False
        assert path.read_bytes() == b"damaged"
    finally:
        path.write_bytes(original)


@pytest.mark.parametrize("failure", ["error", "cancel", "cancel_after_commit"])
async def test_review_failed_replacement_keeps_live_client_and_snapshot(runtime, monkeypatch, failure):
    client, old = runtime
    initial = deepcopy(state.registry.state_snapshots)
    disk = state.load_state()
    old["client"].disconnect = AsyncMock()
    candidate = state.client_factory("192.168.1.31")
    candidate.disconnect = AsyncMock()
    monkeypatch.setattr(state, "client_factory", lambda _: candidate)
    entered, release = threading.Event(), threading.Event()

    def fail(records):
        if failure == "cancel_after_commit":
            persistence.save_state(records)
        entered.set()
        assert release.wait(3)
        raise OSError("disk unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(state, "save_state", fail)
        task = asyncio.create_task(state.apply_config(DeviceConfig(id="outcomes", host=candidate.host)))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            if failure.startswith("cancel"):
                task.cancel()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError if failure.startswith("cancel") else OSError):
            await task
    assert state.registry.get("outcomes") is old and not old.get("retired")
    assert state.registry.state_snapshots == initial
    assert state.load_state() == disk
    candidate.disconnect.assert_awaited_once()
    old["client"].disconnect.assert_not_awaited()
    assert (await client.post("/command", json={**POWER, "idempotency_key": "live"})).status_code == 200
    assert len(old["client"].calls) == 1


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("after", [False, True])
def test_review_interrupted_bootstrap_recovers_only_exact_snapshot(tmp_path, monkeypatch, legacy, after):
    path = tmp_path / "state.json"
    monkeypatch.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(path))
    record = {"mac": "aabbccddeeff", "device_id": MASTER,
              "owner": {"container_id": "local", "integration_id": "wled"}}
    if legacy:
        path.write_text(json.dumps({"old": record}), encoding="utf-8")
    replace = persistence._replace

    def interrupt(target, content):
        if target == path:
            if after:
                replace(target, content)
            raise OSError("interrupted commit")
        replace(target, content)

    with monkeypatch.context() as patch:
        patch.setattr(persistence, "_replace", interrupt)
        with pytest.raises(OSError):
            persistence.save_state({"new": record})
    prior = path.read_bytes() if path.exists() else None
    path.write_bytes(b'{"tampered":true}')
    with pytest.raises(ValueError):
        persistence.save_state({})
    if prior is None:
        path.unlink()
    else:
        path.write_bytes(prior)
    assert list(state.load_state()) == (["new"] if after else ["old"] if legacy else [])
    persistence.save_state({"new": record})
    path.unlink()
    with pytest.raises(ValueError):
        persistence.save_state({})


@pytest.mark.parametrize("field", ["effect", "palette", "preset"])
async def test_review_remapped_catalog_name_does_not_confirm_new_id(runtime, field):
    client, entry = runtime
    if field == "palette":
        device = entry["device"]
        effect = device.effects[device.state.segments[0].effect_id]
        object.__setattr__(effect, "metadata", EffectMetadata._deserialize("!,!;!;!;1"))
    catalog = getattr(entry["device"], field + "s")
    original = next(iter(catalog))
    payload = {**POWER, "args": {field: catalog[original].name}, "idempotency_key": "named",
               "command": "activate_preset" if field == "preset" else "set_" + field}
    if field == "preset":
        payload["entity_id"] = MASTER
    assert (await client.post("/command", json=payload)).status_code == 200
    entry = await cold_restart(entry)
    assert (await client.post("/command", json=payload)).status_code == 200
    assert not entry["client"].calls
    new = max(catalog) + 1
    catalog[new] = catalog.pop(original)
    target = entry["device"].state
    setattr(target if field == "preset" else target.segments[0], field + "_id", new)
    restored = await cold_restart(entry)
    assert_unknown(await client.post("/command", json=payload))
    assert not restored["client"].calls


async def test_review_mixed_capacity_restart_keeps_pending_and_newest_completion(runtime, monkeypatch):
    client, entry = runtime
    monkeypatch.setattr(persistence, "MAX_RECEIPTS", 3)

    async def send(key):
        return await client.post("/command", json={**POWER, "idempotency_key": key})

    with monkeypatch.context() as patch:
        patch.setattr(entry["client"], "segment", AsyncMock(side_effect=TimeoutError))
        assert_unknown(await send("pending"))
    for key in ("old", "recent"):
        assert (await send(key)).status_code == 200
    restored = await cold_restart(entry)
    assert (await send("new")).status_code == 200
    assert len(restored["client"].calls) == 1
    restored = await cold_restart(restored)
    assert_unknown(await send("pending"))
    for key in ("recent", "new"):
        assert (await send(key)).status_code == 200
    assert not restored["client"].calls
    assert (await send("old")).status_code == 200
    assert len(restored["client"].calls) == 1


async def test_ambiguous_key_survives_cold_restart_without_redispatch(runtime):
    client, entry = runtime
    first = entry["client"]

    async def lost(segment_id, **kwargs):
        first.calls.append(("segment", kwargs))
        raise TimeoutError("lost reply")

    first.segment = lost
    payload = {**POWER, "idempotency_key": "private-key-one"}
    assert_unknown(await client.post("/command", json=payload))
    restored = await cold_restart(entry)
    replay = await client.post("/command", json=payload)
    assert len(first.calls) == 1 and restored["client"].calls == []
    assert_unknown(replay)
    assert "state" not in replay.json()
    conflict = await client.post("/command", json={**payload, "args": {"on": True}})
    assert conflict.status_code == 400 and not restored["client"].calls


@pytest.mark.parametrize("matches", [True, False])
async def test_confirmed_restart_requires_current_target_and_never_resends(runtime, matches, tmp_path):
    client, entry = runtime
    payload = {**POWER, "idempotency_key": "private-key-two"}
    assert (await client.post("/command", json=payload)).status_code == 200
    assert all(b"private-key-two" not in p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    restored = await cold_restart(entry)
    restored["device"].state.segments[0].on = not matches
    response = await client.post("/command", json=payload)
    assert not restored["client"].calls
    assert response.status_code == (200 if matches else 400)
    assert response.json()["device_confirmed"] is matches


@pytest.mark.parametrize("damage", [None, b"", b"{}", b'{"version":1}', b"invalid"])
async def test_missing_or_corrupt_store_cannot_be_reset_by_config(runtime, tmp_path, damage):
    client, entry = runtime
    path = tmp_path / "state.json"
    original = path.read_bytes()
    if damage is None:
        path.unlink()
    else:
        path.write_bytes(damage)
    try:
        with pytest.raises((ValueError, OSError)):
            await state.apply_config(DeviceConfig(id="outcomes", host=entry["host"]))
        response = await client.post("/command", json={**POWER, "idempotency_key": "damaged"})
        assert_unknown(response)
        assert not entry["client"].calls and not state.registry.get("outcomes")["client"].calls
        assert (path.read_bytes() if path.exists() else None) == damage
    finally:
        path.write_bytes(original)


@pytest.mark.parametrize("fault", ["marker", "checksum", "status", "duplicate", "missing"])
async def test_damaged_pending_record_cannot_become_dispatch_permission(runtime, tmp_path, fault):
    client, entry = runtime
    entry["client"].segment = AsyncMock(side_effect=TimeoutError)
    payload = {**POWER, "idempotency_key": "uncertain"}
    assert_unknown(await client.post("/command", json=payload))
    path = tmp_path / "state.json"
    marker = tmp_path / "state.json.initialized"
    original, initialized = path.read_bytes(), marker.read_bytes()
    data = json.loads(original)
    record = data["records"]["outcomes"]
    rows = record["receipts"]
    assert len(rows) == 1 and rows[0][2] is None

    def encode(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()

    try:
        if fault == "marker":
            marker.unlink()
        elif fault == "checksum":
            rows.clear()
        elif fault == "duplicate":
            rows.append(rows[0])
        elif fault == "missing":
            del record["receipts"]
        else:
            rows[0][2] = 0
        if fault != "checksum":
            data["checksum"] = hashlib.sha256(encode(data["records"])).hexdigest()
        path.write_bytes(encode(data))
        # A different key forces a storage check rather than the in-memory fast path.
        assert_unknown(await client.post("/command", json={**payload, "idempotency_key": "new"}))
        assert entry["client"].segment.await_count == 1
    finally:
        path.write_bytes(original)
        marker.write_bytes(initialized)


async def test_pending_reservation_is_on_disk_at_dispatch_and_survives_cancellation(runtime):
    client, entry = runtime
    payload = {**POWER, "idempotency_key": "private-key-cancel"}
    started = asyncio.Event()

    async def stalled(segment_id, **kwargs):
        started.set()
        await asyncio.Event().wait()

    entry["client"].segment = stalled
    task = asyncio.create_task(client.post("/command", json=payload))
    async with asyncio.timeout(2):
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    restored = await cold_restart(entry)
    restored["device"].state.segments[0].on = False
    assert_unknown(await client.post("/command", json=payload))
    assert not restored["client"].calls
    await state.remove_config("outcomes")
    assert not state.load_state()
    await state.apply_config(DeviceConfig(id="outcomes", host=entry["host"]))
    assert (await client.post("/command", json=payload)).status_code == 200
    assert len(state.registry.get("outcomes")["client"].calls) == 1


async def test_full_pending_store_refuses_new_keys_across_restart(runtime, monkeypatch):
    client, entry = runtime
    monkeypatch.setattr(persistence, "MAX_RECEIPTS", 1)
    entry["client"].segment = AsyncMock(side_effect=TimeoutError)
    payload = {**POWER, "idempotency_key": "pending"}
    assert_unknown(await client.post("/command", json=payload))
    restored = await cold_restart(entry)
    assert (await client.post("/command", json={**payload, "idempotency_key": "new"})).status_code == 400
    assert_unknown(await client.post("/command", json=payload))
    assert not restored["client"].calls


async def test_failed_deconfiguration_can_retry_private_cleanup(runtime, monkeypatch, tmp_path):
    client, entry = runtime
    entry["client"].segment = AsyncMock(side_effect=TimeoutError)
    assert_unknown(await client.post("/command", json={**POWER, "idempotency_key": "remove-me"}))
    with monkeypatch.context() as patch:
        def fail(fd):
            raise OSError("disk full")

        patch.setattr(persistence.os, "fsync", fail)
        with pytest.raises(OSError):
            await state.remove_config("outcomes")
    assert state.registry.get("outcomes") is None
    assert state.load_state()["outcomes"]["receipts"]
    staging = tmp_path / "state.json.tmp"
    staging.write_bytes((tmp_path / "state.json").read_bytes())
    assert await state.remove_config("outcomes")
    assert not staging.exists() and not state.load_state()


async def test_legacy_identity_cache_upgrades_without_assuming_delivery(runtime, tmp_path):
    client, entry = runtime
    old = state.load_state()
    del old["outcomes"]["receipts"]
    (tmp_path / "state.json.initialized").unlink()
    (tmp_path / "state.json").write_text(json.dumps(old), encoding="utf-8")
    upgraded = await cold_restart(entry)
    payload = {**POWER, "idempotency_key": "first-after-upgrade"}
    assert (await client.post("/command", json=payload)).status_code == 200
    assert len(upgraded["client"].calls) == 1
    restored = await cold_restart(upgraded)
    assert (await client.post("/command", json=payload)).status_code == 200
    assert not restored["client"].calls


@pytest.mark.parametrize("phase", ["reserve", "finalize"])
async def test_write_storage_failure_never_grants_retry(runtime, monkeypatch, phase):
    client, entry = runtime
    payload = {**POWER, "idempotency_key": "storage-failure"}
    sync = persistence.os.fsync

    def fail(fd):
        if phase == "reserve" or entry["client"].calls:
            raise OSError("disk full")
        sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(persistence.os, "fsync", fail)
        assert_unknown(await client.post("/command", json=payload))
        assert await storage_ready(client) is False
    assert len(entry["client"].calls) == int(phase == "finalize")
    if phase == "finalize":
        restored = await cold_restart(entry)
        assert await storage_ready(client) is True
        assert_unknown(await client.post("/command", json=payload))
        assert not restored["client"].calls


async def test_sibling_save_during_reservation_cannot_erase_pending_key(runtime, monkeypatch):
    client, entry = runtime
    payload = {**POWER, "idempotency_key": "concurrent"}
    entry["client"].segment = AsyncMock(side_effect=TimeoutError)
    entered, release = threading.Event(), threading.Event()
    sync = persistence.os.fsync

    def pause(fd):
        if not entered.is_set():
            entered.set()
            assert release.wait(3)
        sync(fd)

    monkeypatch.setattr(persistence.os, "fsync", pause)
    pending = asyncio.create_task(client.post("/command", json=payload))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        sibling = asyncio.create_task(state.apply_config(DeviceConfig(id="other", host="192.168.1.21")))
        await asyncio.sleep(0)
        assert not entry["client"].segment.await_count
    finally:
        release.set()
    await sibling
    assert_unknown(await pending)
    await state.remove_config("other")
    restored = await cold_restart(entry)
    assert_unknown(await client.post("/command", json=payload))
    assert not restored["client"].calls


async def test_same_key_scoped_to_configuration_and_owner(runtime, monkeypatch):
    client, entry = runtime
    payload = {**POWER, "idempotency_key": "scoped"}
    entry["client"].segment = AsyncMock(side_effect=TimeoutError)
    assert_unknown(await client.post("/command", json=payload))
    await state.apply_config(DeviceConfig(id="other", host=entry["host"]))
    try:
        response = await client.post("/command", json={**payload, "config_id": "other"})
        assert response.status_code == 200
        assert len(state.registry.get("other")["client"].calls) == 1
    finally:
        await state.remove_config("other")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "replacement")
    replacement = await cold_restart(entry)
    await state.execute_command(
        replacement, POWER["entity_id"], "set_power", {"on": False}, idempotency_key="scoped"
    )
    assert len(replacement["client"].calls) == 1


@pytest.mark.parametrize("mode", ["confirmed", "reconciled", "unknown"])
async def test_http_receipt(runtime, mode):
    client, entry = runtime
    fake = entry["client"]
    original = fake.segment

    async def write(segment_id, **kwargs):
        if mode == "unknown":
            fake.calls.append(("segment", kwargs))
        else:
            await original(segment_id, **kwargs)
        if mode != "confirmed":
            raise TimeoutError("lost reply")

    fake.segment = write
    payload = {**POWER, "idempotency_key": "one"}
    response = await client.post("/command", json=payload)
    if mode == "unknown":
        assert_unknown(response)
        assert_unknown(await client.post("/command", json=payload))
    else:
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True and body["device_confirmed"] is True
        assert body["outcome"] == "confirmed"
        assert body["recovered_after_ambiguous_write"] is (mode == "reconciled")
    assert len(fake.calls) == 1


@pytest.mark.parametrize("stage", ["preflight", "readback"])
@pytest.mark.parametrize(
    "fault",
    [
        "missing", "retained", "wrong_mac", "malformed_mac", "duplicate", "wrong_id", "bool_id",
        "missing_on", "null_on", "number_on", "string_on", "parsed_null", "contradiction",
        "offline", "unexpected",
    ],
)
async def test_only_fresh_matching_target_proves_power(runtime, stage, fault):
    client, entry = runtime
    fake = entry["client"]
    update = fake.update

    async def observe():
        previous = fake.last_observation
        device = await update()
        if stage == "readback" and not fake.calls:
            return device
        raw = fake.last_observation
        segments = raw["state"]["seg"]
        selected = segments[0]
        if fault == "missing":
            fake.last_observation = None
        elif fault == "retained":
            fake.last_observation = previous
        elif fault == "wrong_mac":
            raw["info"]["mac"] = "112233445566"
        elif fault == "malformed_mac":
            raw["info"]["mac"] += "-"
        elif fault == "duplicate":
            segments.append(deepcopy(selected))
        elif fault == "wrong_id":
            selected["id"] = 8
        elif fault == "bool_id":
            selected["id"] = False
        elif fault == "missing_on":
            del selected["on"]
        elif fault == "null_on":
            selected["on"] = None
        elif fault == "number_on":
            selected["on"] = int(selected["on"])
        elif fault == "string_on":
            selected["on"] = str(selected["on"])
        elif fault == "parsed_null":
            device.state.segments[0].on = None
        elif fault == "contradiction":
            selected["on"] = not selected["on"]
        elif fault == "offline":
            raise OSError("offline")
        else:
            raise KeyError("private adapter detail")
        return device

    async def write(segment_id, **kwargs):
        fake.calls.append((segment_id, kwargs))
        entry["device"].state.segments[segment_id].on = kwargs["on"]

    fake.update = observe
    fake.segment = write
    response = await client.post("/command", json=POWER)
    assert "private adapter detail" not in response.text
    if stage == "preflight":
        assert response.status_code == 400
        assert response.json()["effect_state"] == "not_sent"
        assert response.json()["ok"] is False
        assert not fake.calls
    else:
        assert_unknown(response)
        assert len(fake.calls) == 1


@pytest.mark.parametrize("key", [None, "same-key"])
async def test_contradictory_duplicate_neither_replays_nor_claims_success(runtime, key):
    client, entry = runtime
    payload = {**POWER, "idempotency_key": key}
    assert (await client.post("/command", json=payload)).json()["ok"] is True
    entry["device"].state.segments[0].on = True
    response = await client.post("/command", json=payload)
    assert response.json()["ok"] is False
    assert len(entry["client"].calls) == 1


@pytest.mark.parametrize("lock", ["command_lock", "refresh_lock"])
async def test_expired_waiter_never_writes_after_release(runtime, monkeypatch, lock):
    client, entry = runtime
    monkeypatch.setattr(state, "COMMAND_BUDGET_SECONDS", 0.12)
    async with entry[lock]:
        async with asyncio.timeout(0.5):
            response = await client.post("/command", json=POWER)
    await asyncio.sleep(0)
    assert response.status_code == 400
    assert response.json()["effect_state"] == "not_sent"
    assert not entry["client"].calls


@pytest.mark.parametrize("stage", ["preflight", "write", "readback"])
async def test_deadline_reserves_readback_and_no_late_send(runtime, monkeypatch, stage):
    client, entry = runtime
    fake = entry["client"]
    monkeypatch.setattr(state, "COMMAND_BUDGET_SECONDS", 0.24)
    update = fake.update
    reads = []

    async def observe():
        reads.append(len(fake.calls))
        if stage == "preflight" or (stage == "readback" and fake.calls):
            await asyncio.Event().wait()
        return await update()

    async def write(segment_id, **kwargs):
        fake.calls.append((segment_id, kwargs))
        entry["device"].state.segments[segment_id].on = False
        if stage == "write":
            await asyncio.Event().wait()

    fake.update = observe
    fake.segment = write
    async with asyncio.timeout(0.6):
        response = await client.post("/command", json=POWER)
    if stage == "preflight":
        assert response.status_code == 400
        assert not fake.calls
    else:
        assert reads == [0, 1] and len(fake.calls) == 1
        if stage == "write":
            assert response.json()["recovered_after_ambiguous_write"] is True
        else:
            assert_unknown(response)


async def test_poll_cannot_replace_preflight_or_reconciliation(runtime):
    client, entry = runtime
    fake = entry["client"]
    started, release = asyncio.Event(), asyncio.Event()
    order = []
    update = fake.update

    async def observe():
        order.append("get")
        return await update()

    async def write(segment_id, **kwargs):
        started.set()
        await release.wait()
        order.append("write")
        entry["device"].state.segments[segment_id].on = False

    fake.update, fake.segment = observe, write
    async with asyncio.timeout(1):
        command = asyncio.create_task(client.post("/command", json=POWER))
        await started.wait()
        poll = asyncio.create_task(state.refresh_entry(entry))
        await asyncio.sleep(0)
        release.set()
        response, _ = await asyncio.gather(command, poll)
    assert order == ["get", "write", "get", "get"]
    assert response.json()["ok"] is True


@pytest.mark.parametrize("key", [None, "same"])
async def test_sdk_failure_is_not_wrapped_as_success_or_retried(runtime, key):
    _, entry = runtime
    fake = entry["client"]

    async def lost(segment_id, **kwargs):
        fake.calls.append((segment_id, kwargs))
        raise ValueError("lost after possible write")

    fake.segment = lost
    for _ in range(2):
        result = await state.automations.dispatch(POWER, idempotency_key=key)
        assert result.ok is False and result.retryable is False
        assert result.metadata["effect_state"] == "unknown"
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    ("command", "args", "key", "bad"),
    [
        ("set_power", {"on": False}, "on", None),
        ("set_brightness", {"brightness": 1}, "bri", True),
        ("set_brightness", {"brightness": 1}, "on", False),
        ("set_color", {"rgb": [1, 2, 3]}, "col", [[True, 2, 3]]),
        ("set_color", {"rgb": [1, 2, 3]}, "col", [[1, 2]]),
        ("set_color", {"rgb": [1, 2, 3]}, "on", False),
        ("set_effect", {"effect": 0}, "fx", False),
        ("set_effect", {"effect": 0}, "on", False),
        ("activate_preset", {"preset": 1}, "ps", True),
    ],
)
async def test_explicit_fields_including_implicit_power_required(runtime, command, args, key, bad):
    client, entry = runtime
    fake = entry["client"]
    update = fake.update
    master = command in {"set_power", "activate_preset"}

    async def corrupt_raw():
        device = await update()
        if fake.calls:
            observed = fake.last_observation["state"]
            target = observed if master else observed["seg"][0]
            target[key] = bad
        return device

    fake.update = corrupt_raw
    payload = {**POWER, "command": command, "args": args}
    if master:
        payload["entity_id"] = MASTER
    assert_unknown(await client.post("/command", json=payload))
    assert len(fake.calls) == 1


async def test_inflight_sdk_duplicate_and_cancelled_send_remain_unknown(runtime):
    _, entry = runtime
    fake = entry["client"]
    started = asyncio.Event()

    async def stalled(segment_id, **kwargs):
        fake.calls.append((segment_id, kwargs))
        started.set()
        await asyncio.Event().wait()

    fake.segment = stalled
    async with asyncio.timeout(1):
        pending = asyncio.create_task(state.automations.dispatch(POWER, idempotency_key="one"))
        await started.wait()
        try:
            duplicate = await state.automations.dispatch(POWER, idempotency_key="one")
            assert duplicate.metadata["effect_state"] == "unknown"
        finally:
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        replay = await state.automations.dispatch(POWER, idempotency_key="one")
        assert replay.metadata["effect_state"] == "unknown"
    assert len(fake.calls) == 1


@pytest.mark.parametrize("key", ["container_id", "integration_id"])
@pytest.mark.parametrize("nested", [False, True])
async def test_conflicting_owner_rejected_before_send(runtime, key, nested):
    client, entry = runtime
    override = {key: "another-owner"}
    payload = {**POWER, **({"target": override} if nested else override)}
    response = await client.post("/command", json=payload)
    assert response.status_code == 400
    assert not entry["client"].calls


@pytest.mark.parametrize("mode", ["echo_only", "lost_applied", "lost_not_applied", "applied", "refresh"])
async def test_route_through_vendor_adapter_one_post_and_real_get_evidence(runtime, monkeypatch, mode):
    client, entry = runtime
    entry["client"] = SafeWLEDClient(entry["host"])
    raw = json.loads((FIXTURES / "rgb.json").read_text(encoding="utf-8"))
    calls = []

    @asynccontextmanager
    async def wire(session, method, url, **kwargs):
        calls.append((method, url.path, kwargs.get("json")))
        if method == "POST":
            if mode in {"lost_applied", "applied"}:
                raw["state"]["seg"][0]["on"] = False
            if mode.startswith("lost"):
                raise aiohttp.ServerDisconnectedError()
            result = deepcopy(raw["state"])
            result["seg"][0]["on"] = False
        else:
            result = {
                "/json": raw,
                "/json/si": raw,
                "/presets.json": {},
                "/json/effects": raw["effects"],
                "/json/palettes": raw["palettes"],
                "/json/fxdata": [],
                "/json/cfg": {},
            }[url.path]
        yield SimpleNamespace(
            status=200, headers={"Content-Type": "application/json"},
            read=AsyncMock(return_value=json.dumps(result).encode()),
        )

    monkeypatch.setattr(aiohttp.ClientSession, "request", wire)
    monkeypatch.setattr(aiohttp.ClientSession, "_request", AsyncMock(side_effect=AssertionError("network")))
    if mode == "refresh":
        response = await client.post("/command", json={**POWER, "command": "refresh", "args": {}})
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True and body["outcome"] == "success"
        assert body["operation"] == "read" and body["state"]["source"] == "command"
        assert not {"device_confirmed", "confirmation_status", "effect_state"} & body.keys()
        assert calls and all(method == "GET" for method, _, _ in calls)
        return
    response = await client.post("/command", json=POWER)
    assert [item for item in calls if item[0] == "POST"] == [
        ("POST", "/json/state", {"seg": [{"id": 0, "on": False}]})
    ]
    assert calls[0][0] == calls[-1][0] == "GET"
    if mode in {"echo_only", "lost_not_applied"}:
        assert_unknown(response)
    else:
        assert response.json()["device_confirmed"] is True
        assert response.json()["recovered_after_ambiguous_write"] is (mode == "lost_applied")


@pytest.mark.parametrize(
    ("command", "params", "args"),
    [
        ("set_power", {"on": False}, {"on": 0}),
        ("set_brightness", {"brightness": 1}, {"brightness": True}),
        ("set_brightness", {"brightness": 1}, {"brightness": 1.0}),
        ("set_color", {"rgb": [1, 2, 0]}, {"rgb": [1, 2, False]}),
    ],
)
async def test_different_argument_types_never_dispatch(runtime, command, params, args):
    client, entry = runtime
    payload = {**POWER, "command": command, "params": params, "args": args}
    response = await client.post("/command", json=payload)
    assert response.status_code == 400
    result = await state.automations.dispatch({**payload, "args": params, "params": args})
    assert result.ok is False
    assert not entry["client"].calls


async def test_same_key_waiter_times_out_after_original_dispatch(runtime, monkeypatch):
    client, entry = runtime
    fake = entry["client"]
    monkeypatch.setattr(state, "COMMAND_BUDGET_SECONDS", 0.6)
    reading, release, writing = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = fake.update
    queued = asyncio.Event()

    class ObservedLock(asyncio.Lock):
        async def acquire(self):
            if self.locked():
                queued.set()
            return await super().acquire()

    entry["command_lock"] = ObservedLock()

    async def observe():
        reading.set()
        await release.wait()
        return await original()

    async def write(segment_id, **kwargs):
        fake.calls.append((segment_id, kwargs))
        writing.set()
        await asyncio.Event().wait()

    fake.update, fake.segment = observe, write
    payload = {**POWER, "idempotency_key": "queued"}
    async with asyncio.timeout(2):
        first = asyncio.create_task(client.post("/command", json=payload))
        await reading.wait()
        duplicate = asyncio.create_task(client.post("/command", json=payload))
        await queued.wait()
        release.set()
        await writing.wait()
        second_result, first_result = await asyncio.gather(duplicate, first)
    assert_unknown(first_result)
    assert_unknown(second_result)
    assert len(fake.calls) == 1


@pytest.mark.parametrize("stage", ["write", "readback"])
async def test_slow_unkeyed_cancellation_blocks_immediate_repeat(runtime, monkeypatch, stage):
    client, entry = runtime
    fake = entry["client"]
    monkeypatch.setattr(state, "COALESCE_SECONDS", 0.08)
    started = asyncio.Event()
    original = fake.update

    async def observe():
        if stage == "readback" and fake.calls:
            started.set()
            await asyncio.Event().wait()
        return await original()

    async def write(segment_id, **kwargs):
        fake.calls.append((segment_id, kwargs))
        if stage == "write":
            started.set()
            await asyncio.Event().wait()

    fake.update, fake.segment = observe, write
    async with asyncio.timeout(1):
        first = asyncio.create_task(state.automations.dispatch(POWER))
        await started.wait()
        await asyncio.sleep(0.1)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        fake.update = original
        fake.segment = AsyncMock()
        response = await client.post("/command", json=POWER)
    assert_unknown(response)
    fake.segment.assert_not_awaited()
    assert len(fake.calls) == 1


@pytest.mark.parametrize("reconfigure", [False, True])
async def test_cancelled_signature_survives_successful_sibling_until_expiry(runtime, monkeypatch, reconfigure):
    client, entry = runtime
    fake = entry["client"]
    original = fake.segment
    started = asyncio.Event()
    monkeypatch.setattr(state, "COALESCE_SECONDS", 0.25)

    async def stalled(segment_id, **kwargs):
        fake.calls.append((segment_id, kwargs))
        started.set()
        await asyncio.Event().wait()

    fake.segment = stalled
    async with asyncio.timeout(2):
        pending = asyncio.create_task(state.automations.dispatch(POWER))
        await started.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        fake.segment = original
        sibling = {**POWER, "entity_id": f"{MASTER}-segment-1"}
        assert (await client.post("/command", json=sibling)).json()["device_confirmed"] is True
        assert len(fake.calls) == 2
        if reconfigure:
            await state.apply_config(DeviceConfig(id="outcomes", host=entry["host"], alias="replacement"))
            assert entry["retired"] is True
            fake = state.registry.get("outcomes")["client"]
        before = len(fake.calls)
        assert_unknown(await client.post("/command", json=POWER))
        assert len(fake.calls) == before
        await asyncio.sleep(0.28)
        assert (await client.post("/command", json=POWER)).json()["device_confirmed"] is True
        assert len(fake.calls) == before + 1


async def test_full_coalescing_guard_preserves_all_live_signatures(runtime, monkeypatch):
    client, entry = runtime
    monkeypatch.setattr(state, "MAX_UNKEYED_MARKERS", 2)
    monkeypatch.setattr(state, "COALESCE_SECONDS", 0.25)
    fake = entry["client"]
    fake.segment = AsyncMock(side_effect=OSError("lost"))
    requests = [
        {**POWER, "command": "set_brightness", "args": {"brightness": value}}
        for value in (11, 12, 13)
    ]
    for payload in requests[:2]:
        assert_unknown(await client.post("/command", json=payload))
    rejected = await client.post("/command", json=requests[2])
    assert rejected.status_code == 400 and rejected.json()["effect_state"] == "not_sent"
    for payload in requests[:2]:
        assert_unknown(await client.post("/command", json=payload))
    assert fake.segment.await_count == 2
    await asyncio.sleep(0.28)
    assert_unknown(await client.post("/command", json=requests[2]))
    assert fake.segment.await_count == 3
