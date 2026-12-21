import asyncio
import json
import sqlite3
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from test_adb_parent_sidecar_asgi import SIDECAR_SRC

from piphi_network_android_tv import lifecycle, state
from piphi_network_android_tv.adb_sidecar_client import (
    AdbSidecarClient,
    AdbSidecarError,
)
from piphi_network_android_tv.app import create_app
from piphi_network_android_tv.routes import config
from piphi_network_android_tv.runtime_service import AndroidTVRuntimeService
from piphi_network_android_tv.schemas import DeviceConfig

pytestmark = pytest.mark.anyio
DEVICE = {"id": "tv", "host": "192.0.2.30", "transport": "adb", "enable_controls": True}
HEADERS = {"X-Container-Id": "test-container", "X-PiPhi-Integration-Token": "test-token"}


@pytest.fixture
async def pair(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SIDECAR_SRC))
    monkeypatch.setenv("PIPHI_ANDROID_ADB_SIDECAR_TOKEN", "private-canary")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "installation-canary")
    monkeypatch.setenv("PIPHI_ANDROID_ADB_SIDECAR_URL", "http://side")
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "ledger.sqlite"))
    side = import_module("piphi_android_adb_sidecar.state")
    transport = import_module("piphi_android_adb_sidecar.transport")
    peer = httpx.ASGITransport(app=import_module("piphi_android_adb_sidecar.app").create_app())
    for registry in (state.registry, side.registry):
        monkeypatch.setattr(registry, "entries", {})
        monkeypatch.setattr(registry, "state_snapshots", {})
    monkeypatch.setattr(side, "controllers", {})
    monkeypatch.setattr(side, "_pending_cleanup", {})
    monkeypatch.setattr(config, "_failed_generation", None)
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)
    link = SimpleNamespace(fault=None, calls=[], closed=[], side=side, errors=[])

    class Session:
        connected = authorized = True
        target_id = "adb-synthetic"

        def __init__(self, device):
            self.metadata = {}
            self.queue = transport.BoundedQueue(device.queue_capacity)
            self.endpoint = device.host

        async def open(self):
            if link.fault == "candidate":
                raise OSError("private-canary")

        async def close(self):
            if link.fault in ("disconnect", "candidate"):
                raise OSError("private-canary")
            link.closed.append(self.endpoint)

    monkeypatch.setattr(side, "session_factory", Session)

    async def forward(request):
        path = request.url.path
        link.calls.append(path)
        assert path in {"/config", "/deconfigure", "/v1/adb/snapshot", "/state"}
        if path == "/state" and hasattr(link, "inventory"):
            return httpx.Response(200, json=link.inventory)
        if path == "/config" and link.fault == "ambiguous":
            await peer.handle_async_request(request)
            raise httpx.RemoteProtocolError("private-canary")
        if path == "/v1/adb/snapshot" and link.fault == "pause":
            response = await peer.handle_async_request(request)
            link.waiting.set()
            await link.resume.wait()
            return response
        if path == "/v1/adb/snapshot" and link.fault in ("rollback", "invalid-snapshot"):
            return httpx.Response(200, json={})
        if path == "/deconfigure":
            assert "test-container" not in request.content.decode()
            if link.fault in ("offline", "rollback", "ambiguous"):
                return httpx.Response(503, json={"detail": "private-canary"})
            if link.fault == "cancel":
                raise asyncio.CancelledError
            if link.fault == "lost":
                await peer.handle_async_request(request)
                raise httpx.RemoteProtocolError("private-canary")
            if link.fault == "alternate":
                response = await peer.handle_async_request(request)
                await response.aread()
                receipt = response.json()
                return httpx.Response(200, json={
                    "ok": True, "configId": receipt["config_id"], "removed": receipt["removed"],
                })
            if isinstance(link.fault, dict):
                key = json.loads(request.content)["config_id"]
                return httpx.Response(200, json={
                    "status": "deconfigured", "config_id": key, "removed": True,
                    **link.fault,
                })
        response = await peer.handle_async_request(request)
        if response.is_error:
            await response.aread()
            link.errors.append((response.status_code, response.json()["detail"]))
        return response

    async with httpx.AsyncClient(transport=httpx.MockTransport(forward), base_url="http://side") as http:
        link.http = http

        def restart():
            state.registry.entries.clear()
            state.registry.state_snapshots.clear()
            config._failed_generation = None
            state.runtime.process_state.current_generation = None
            link.adb = AdbSidecarClient(client=http)
            service = AndroidTVRuntimeService(
                registry=state.registry, sessions=None, credentials=None, adb=link.adb,
            )
            monkeypatch.setattr(state, "android_tv_service", service)

        link.restart = restart
        restart()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app()), base_url="http://parent", headers=HEADERS,
        ) as client:
            link.client = client
            assert (await client.post("/config", json=DEVICE)).status_code == 200
            yield link


@pytest.mark.parametrize("fault", [
    "offline", "lost", {"config_id": "sibling"}, {"configId": "sibling"},
    {"removed": 1}, {"status": "failed"}, {"ok": False}, {"error": "private-canary"},
    {"metadata": {"remaining_configs": "invalid"}},
])
async def test_unconfirmed_cleanup_revokes_and_retries(pair, fault):
    pair.fault = fault
    result = await pair.client.post("/deconfigure", json={"configId": "tv"})
    assert result.status_code == 503 and "canary" not in result.text
    assert not state.registry.ids() and not state.registry.state_snapshots
    assert bool(pair.side.controllers) == (fault != "lost")
    before = list(pair.calls)
    assert (await pair.client.post("/config", json=DEVICE)).status_code == 503
    command = {
        "command": "send_key", "args": {"key": "HOME"}, "config_id": "tv",
        "device_id": "adb-synthetic", "entity_id": "adb-synthetic",
    }
    assert (await pair.client.post("/command", json=command)).status_code == 400
    with pytest.raises(HTTPException):
        await state.android_tv_service.send_key("tv", "HOME")
    with pytest.raises(AdbSidecarError):
        await pair.adb.send_key("tv", "HOME", timeout_ms=500)
    assert pair.calls == before
    pair.fault = None
    retry = await pair.client.post("/deconfigure/tv")
    assert retry.status_code == 200
    assert retry.json() == {
        "status": "deconfigured", "config_id": "tv", "removed": fault != "lost",
        "metadata": {"remaining_configs": []},
    }
    assert not pair.side.controllers and pair.closed == [DEVICE["host"]]
    assert (await pair.client.post("/deconfigure/tv")).json()["removed"] is False
    assert pair.calls.count("/deconfigure") == 2


async def test_alternate_core_receipt_is_normalized_without_leaking_private_id(pair):
    pair.fault = "alternate"
    response = await pair.client.post("/deconfigure", json={"config_id": "tv"})
    assert response.json() == {
        "status": "deconfigured", "config_id": "tv", "removed": True,
        "metadata": {"remaining_configs": []},
    }
    assert not pair.side.controllers


@pytest.mark.parametrize("scope", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_ID"])
async def test_same_id_sibling_cannot_replace_or_retire_controller(pair, monkeypatch, scope):
    monkeypatch.setenv(scope, "other-owner")
    sibling = AdbSidecarClient(client=pair.http)
    with pytest.raises(AdbSidecarError):
        await sibling.configure(DeviceConfig(**{**DEVICE, "host": "192.0.2.31"}))
    with pytest.raises(AdbSidecarError):
        await sibling.remove("tv")
    assert not pair.closed and len(pair.side.controllers) == 1
    assert (await pair.adb.snapshot("tv")).authorized


async def test_cancel_then_snapshot_retries_before_acknowledging_generation(pair):
    pair.fault = "cancel"
    with pytest.raises(asyncio.CancelledError):
        await config.deconfigure_by_path("tv")
    assert not state.registry.ids()
    batch = {"container_id": "test-container", "configs": [], "generation": 9}
    pair.fault = "offline"
    assert (await pair.client.post("/config/sync", json=batch)).status_code == 503
    assert state.config_sync.get_current_generation() is None
    pair.fault = None
    assert (await pair.client.post("/config/sync", json=batch)).json()["status"] == "synced"
    assert not pair.side.controllers and state.config_sync.get_current_generation() == 9


@pytest.mark.parametrize("operation", ["key", "refresh"])
async def test_late_snapshot_cannot_restore_revoked_lease(pair, operation):
    pair.waiting, pair.resume = asyncio.Event(), asyncio.Event()
    pair.fault = "pause"
    service = state.android_tv_service
    task = asyncio.create_task(
        service.send_key("tv", "HOME") if operation == "key" else service.refresh("tv")
    )
    await asyncio.wait_for(pair.waiting.wait(), 2)
    pair.fault = "offline"
    assert (await pair.client.post("/deconfigure/tv")).status_code == 503
    pair.resume.set()
    with pytest.raises(HTTPException):
        await task
    assert not state.registry.state_snapshots
    assert "/v1/adb/execute" not in pair.calls


async def test_fresh_interpreter_cannot_restore_revoked_tv(pair, tmp_path):
    pair.fault = "offline"
    assert (await pair.client.post("/deconfigure/tv")).status_code == 503
    probe = Path(__file__).with_name("adb_restart_probe.py")
    result = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-I", "-B", str(probe)], cwd=tmp_path,
        capture_output=True, timeout=20, check=False,
    )
    assert result.returncode == 0, result.stderr.decode()
    pair.restart()
    pair.fault = None
    assert (await pair.client.post("/deconfigure/tv")).json()["removed"] is True
    assert not pair.side.controllers
    pair.restart()
    stale = {"container_id": "test-container", "generation": 10, "configs": [DEVICE]}
    assert (await pair.client.post("/config/sync", json=stale)).status_code == 503
    assert not state.registry.ids() and not pair.side.controllers
    for file in tmp_path.glob("*.sqlite*"):
        data = file.read_bytes()
        for private in (b"canary", b"test-token", b"test-container", b"192.0.2.30"):
            assert private not in data


async def test_before_headers_failure_is_retryable_after_restart(pair):
    assert (await pair.client.post("/deconfigure/tv")).status_code == 200
    pair.fault = "ambiguous"
    response = await pair.client.post("/config", json=DEVICE)
    assert response.status_code >= 500 and "canary" not in response.text
    assert pair.side.controllers and not state.registry.ids()
    pair.restart()
    pair.fault = None
    assert (await pair.client.post("/deconfigure/tv")).json()["removed"] is True
    assert not pair.side.controllers


async def test_pending_preflight_does_not_retire_healthy_sibling(pair):
    pair.fault = "offline"
    assert (await pair.client.post("/deconfigure/tv")).status_code == 503
    state.registry.set("healthy", {"config_id": "healthy", "transport": "remote_v2"})
    batch = {"container_id": "test-container", "generation": 12, "configs": []}
    assert (await pair.client.post("/config/sync", json=batch)).status_code == 503
    assert state.registry.ids() == ["healthy"]
    assert state.config_sync.get_current_generation() is None


async def test_first_removal_failure_before_snapshot_apply_preserves_healthy_sibling(pair):
    pair.fault = "disconnect"
    state.registry.set("healthy", {"config_id": "healthy", "transport": "remote_v2"})
    batch = {"container_id": "test-container", "generation": 13,
             "configs": [{"id": "healthy", "host": "192.0.2.31"}]}
    result = await pair.client.post("/config/sync", json=batch)
    assert result.status_code == 503 and state.registry.ids() == ["healthy"]
    assert state.config_sync.get_current_generation() is None


@pytest.mark.parametrize("env", ["PIPHI_ANDROID_ADB_SIDECAR_URL", "PIPHI_ANDROID_ADB_SIDECAR_TOKEN"])
async def test_changed_sidecar_cannot_acknowledge_original_cleanup(pair, monkeypatch, env):
    pair.fault = "offline"
    assert (await pair.client.post("/deconfigure/tv")).status_code == 503
    before = list(pair.calls)
    monkeypatch.setenv(env, "http://other")
    pair.restart()
    pair.fault = None
    assert (await pair.client.post("/deconfigure/tv")).status_code == 503
    assert pair.calls == before and pair.side.controllers


async def test_legacy_unscoped_target_requires_manual_resolution(pair, monkeypatch):
    assert (await pair.client.post("/deconfigure/tv")).status_code == 200
    with monkeypatch.context() as legacy:
        legacy.delenv("PIPHI_CONTAINER_ID")
        await AdbSidecarClient(client=pair.http).configure(DeviceConfig(**DEVICE))
    pair.restart()
    before = pair.calls.count("/deconfigure")
    response = await pair.client.post("/deconfigure/tv")
    assert response.status_code in (409, 503)
    assert pair.calls.count("/deconfigure") == before and "tv" in pair.side.controllers


@pytest.mark.parametrize("phase", ["reserve", "removed"])
async def test_write_failure_cannot_drop_durable_reservation(pair, phase):
    path = pair.adb.cleanup.path
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TRIGGER fail_update BEFORE UPDATE ON adb_cleanup "
            "WHEN NEW.phase = '" + ("reserved" if phase == "reserve" else "removed") + "' "
            "BEGIN SELECT RAISE(ABORT, 'private-canary'); END"
        )
    before = pair.calls.count("/deconfigure")
    result = await pair.client.post("/deconfigure/tv")
    assert result.status_code == 503 and "canary" not in result.text
    assert not state.registry.ids() and not state.registry.state_snapshots
    assert pair.calls.count("/deconfigure") == before + int(phase == "removed")
    with sqlite3.connect(path) as db:
        db.execute("DROP TRIGGER fail_update")
    pair.restart()
    assert (await pair.client.post("/config", json=DEVICE)).status_code == 503
    retry = await pair.client.post("/deconfigure/tv")
    assert retry.status_code == 200 and retry.json()["removed"] is (phase == "reserve")
    assert not pair.side.controllers


async def test_unavailable_store_prevents_configuration_and_false_absence(pair):
    assert (await pair.client.post("/deconfigure/tv")).status_code == 200
    pair.adb.cleanup.path.write_bytes(b"unreadable sqlite database")
    pair.restart()
    before = list(pair.calls)
    for path, body in (("/config", DEVICE), ("/deconfigure/tv", {})):
        response = await pair.client.post(path, json=body)
        assert response.status_code == 503
    assert pair.calls == before and not state.registry.ids()


async def test_clean_shutdown_allows_normal_restore_but_not_after_removal(pair):
    await pair.adb.close()
    pair.restart()
    body = {"container_id": "test-container", "generation": 1, "configs": [DEVICE]}
    response = await pair.client.post("/config/sync", json=body)
    assert response.status_code == 200 and state.registry.ids() == ["tv"]
    assert (await pair.client.post("/deconfigure/tv")).status_code == 200
    assert (await pair.client.post("/config/sync", json=body)).status_code == 503
    assert not state.registry.ids()
    assert (await pair.client.post("/config", json=DEVICE)).status_code == 200


async def test_failed_replacement_after_acceptance_revokes_previous_controls(pair):
    # Let the compensating removal succeed, unlike the failed rollback case.
    pair.fault = "invalid-snapshot"
    result = await pair.client.post("/config", json=DEVICE)
    assert result.status_code >= 500 and not pair.side.controllers
    assert not state.registry.ids() and not state.registry.state_snapshots


async def test_changed_installation_cannot_acknowledge_pending_removal(pair, monkeypatch):
    pair.fault = "offline"
    assert (await pair.client.post("/deconfigure/tv")).status_code == 503
    pair.fault = None
    with monkeypatch.context() as other:
        other.setenv("PIPHI_INTEGRATION_ID", "other-installation")
        pair.restart()
        before = pair.calls.count("/deconfigure")
        response = await pair.client.post("/deconfigure/tv")
        assert response.status_code in (409, 503)
        assert pair.calls.count("/deconfigure") == before and pair.side.controllers
    pair.restart()
    assert (await pair.client.post("/deconfigure/tv")).json()["removed"] is True


async def test_failed_reservation_does_not_submit_configuration(pair):
    assert (await pair.client.post("/deconfigure/tv")).status_code == 200
    with sqlite3.connect(pair.adb.cleanup.path) as db:
        db.execute(
            "CREATE TRIGGER no_reservation BEFORE INSERT ON adb_cleanup "
            "BEGIN SELECT RAISE(ABORT, 'private-canary'); END"
        )
    before = list(pair.calls)
    result = await pair.client.post("/config", json=DEVICE)
    assert result.status_code == 503 and "canary" not in result.text
    assert pair.calls == before and not pair.side.controllers


async def test_real_sidecar_failed_disconnect_retains_retry_owner_across_parent_restart(pair):
    pair.fault = "disconnect"
    original = pair.side.get_controller()
    result = await pair.client.post("/deconfigure", json={"config_id": "tv"})
    assert pair.errors == [(503, "adb_cleanup_pending")]
    assert result.status_code == 503 and "canary" not in result.text
    assert not state.registry.ids() and not original.active
    assert pair.side.get_controller_by_target("adb-synthetic") is None
    pair.restart()
    pair.fault = None
    retry = await pair.client.post("/deconfigure/tv")
    assert retry.status_code == 200 and retry.json()["removed"] is True
    assert not pair.side.controllers and pair.closed == [DEVICE["host"]]


async def test_real_sidecar_ownership_conflict_preserves_legacy_controller(pair, monkeypatch):
    # The first deletion committed, but its receipt was lost. Another owner
    # then acquires the sidecar before this parent retries its scoped ID.
    pair.fault = "lost"
    assert (await pair.client.post("/deconfigure/tv")).status_code == 503
    pair.fault = None
    with monkeypatch.context() as legacy:
        legacy.delenv("PIPHI_CONTAINER_ID")
        owner = AdbSidecarClient(client=pair.http)
        await owner.configure(DeviceConfig(**DEVICE))
    pair.restart()
    result = await pair.client.post("/deconfigure/tv")
    assert pair.errors == [(409, "adb_config_ownership_conflict")]
    assert result.status_code == 409 and "removed" not in result.json()
    assert pair.side.get_controller("tv").active and pair.closed == [DEVICE["host"]]
    assert (await pair.client.post("/config", json=DEVICE)).status_code == 503
    await owner.remove("tv")
    pair.restart()
    retry = await pair.client.post("/deconfigure/tv")
    assert retry.status_code == 200 and retry.json()["removed"] is False


async def test_retained_candidate_blocks_absence_even_without_registry_entry(pair, monkeypatch):
    assert (await pair.client.post("/deconfigure/tv")).status_code == 200
    pair.fault = "candidate"
    with monkeypatch.context() as legacy:
        legacy.delenv("PIPHI_CONTAINER_ID")
        owner = AdbSidecarClient(client=pair.http)
        with pytest.raises(AdbSidecarError):
            await owner.configure(DeviceConfig(**DEVICE))
    assert not pair.side.registry.ids() and "tv" in pair.side._pending_cleanup
    pair.restart()
    pair.fault = None
    before = len(pair.calls)
    result = await pair.client.post("/deconfigure/tv")
    assert result.status_code == 409 and "removed" not in result.json()
    assert pair.calls[before:] == ["/state"] and "tv" in pair.side._pending_cleanup
    await owner.remove("tv")
    retry = await pair.client.post("/deconfigure/tv")
    assert retry.status_code == 200 and retry.json()["removed"] is False


@pytest.mark.parametrize("change", [
    {}, {"owned_config_ids": None}, {"owned_config_ids": "tv"},
    {"owned_config_ids": [1]}, {"owned_config_ids": [" "]},
    {"owned_config_ids": ["private-canary", "private-canary"]},
    {"owned_config_ids": ["private-canary", "private-canary"], "summary": {"active_config_count": 2}},
    {"owned_config_ids": [" "], "summary": {"active_config_count": 1}},
    {"owned_config_ids": ["sibling"], "entries": {"tv": {"config_id": "tv"}},
     "summary": {"active_config_count": 1}},
    {"owned_config_ids": [], "entries": {"tv": {"config_id": "tv"}},
     "summary": {"active_config_count": 1}},
    {"owned_config_ids": [], "summary": {"active_config_count": False}},
])
async def test_incomplete_sidecar_inventory_cannot_acknowledge_absence(pair, change):
    assert (await pair.client.post("/deconfigure/tv")).status_code == 200
    pair.inventory = {"entries": {}, "summary": {"active_config_count": 0}, **change}
    response = await pair.client.post("/deconfigure/tv")
    assert response.status_code == 503 and "canary" not in response.text
    assert pair.calls[-1] == "/state"


@pytest.mark.parametrize("outcome", ["empty", "denied", "unavailable", "offline", "invalid", "rotated"])
async def test_only_authoritative_empty_core_read_retries_durable_cleanup(pair, monkeypatch, outcome):
    pair.fault = "offline"
    assert (await pair.client.post("/deconfigure/tv")).status_code == 503
    pair.restart()
    pair.fault = None
    before = len(pair.calls)
    reads = []

    def core(request):
        reads.append(request)
        if outcome == "offline":
            raise httpx.ConnectError("private-canary")
        if outcome == "rotated":
            monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "rotated")
        status = {"denied": 403, "unavailable": 503}.get(outcome, 200)
        return httpx.Response(status, json={} if outcome == "invalid" else [])

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as upstream:
        await lifecycle.startup_sync(state.runtime, upstream)
    assert len(reads) == 1 and reads[0].method == "GET"
    assert reads[0].url.params["container_id"] == "test-container"
    assert all(reads[0].headers[key] == value for key, value in HEADERS.items())
    if outcome == "empty":
        assert pair.calls[before:] == ["/deconfigure"]
        assert not pair.side.controllers and pair.closed == [DEVICE["host"]]
        pair.restart()
        batch = {"container_id": "test-container", "configs": [DEVICE], "generation": 4}
        assert (await pair.client.post("/config/sync", json=batch)).status_code == 503
    else:
        assert not pair.calls[before:] and pair.side.controllers
    assert not state.registry.ids()


async def test_empty_core_retry_after_failed_generation_preserves_replay_fence(pair):
    pair.fault = "disconnect"
    batch = {"container_id": "test-container", "generation": 7, "configs": []}
    assert (await pair.client.post("/config/sync", json=batch)).status_code == 503
    assert pair.side.controllers and not state.registry.ids()
    pair.fault = None
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=[])),
    ) as upstream:
        await lifecycle.startup_sync(state.runtime, upstream)
    assert not pair.side.controllers
    older = {**batch, "generation": 6, "configs": [DEVICE]}
    assert (await pair.client.post("/config/sync", json=older)).json()["status"] == "stale_ignored"


async def test_failed_rollback_can_be_retried_without_a_saved_entry(pair):
    assert (await pair.client.post("/deconfigure/tv")).status_code == 200
    pair.fault = "rollback"
    assert (await pair.client.post("/config", json=DEVICE)).status_code >= 500
    assert pair.side.controllers and not state.registry.ids()
    pair.fault = None
    assert (await pair.client.post("/deconfigure/tv")).json()["removed"] is True
    assert not pair.side.controllers


async def test_revocation_during_endpoint_check_stops_key_before_dispatch(pair, monkeypatch):
    waiting, resume = asyncio.Event(), asyncio.Event()
    checks = 0

    async def check_endpoint(*_args):
        nonlocal checks
        checks += 1
        if checks == 2:
            waiting.set()
            await resume.wait()

    monkeypatch.setattr("piphi_network_android_tv.adb_sidecar_client.require_local_endpoint", check_endpoint)
    monkeypatch.setattr(pair.adb, "_enforce_network_policy", True)
    task = asyncio.create_task(state.android_tv_service.send_key("tv", "HOME"))
    await asyncio.wait_for(waiting.wait(), 2)
    pair.fault = "offline"
    assert (await pair.client.post("/deconfigure/tv")).status_code == 503
    resume.set()
    with pytest.raises(HTTPException):
        await task
    assert "/v1/adb/execute" not in pair.calls
