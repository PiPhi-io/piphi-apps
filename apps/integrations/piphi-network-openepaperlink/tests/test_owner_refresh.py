import asyncio
import json

import httpx
import pytest
from fastapi import HTTPException

from piphi_network_openepaperlink import lifecycle, state
from piphi_network_openepaperlink.ap import AccessPointSnapshot, TagObservation
from piphi_network_openepaperlink.main import app
from piphi_network_openepaperlink.schemas import DeviceConfig

pytestmark = pytest.mark.anyio
HEADERS = {"X-Container-Id": "owner", "X-PiPhi-Integration-Token": "fixture"}
AP = {"id": "one", "host": "192.168.1.2"}


@pytest.fixture
def reads(monkeypatch):
    calls = []

    async def fetch(host):
        calls.append(host)
        return AccessPointSnapshot((TagObservation("0011223344556677", 1),))

    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "fixture")
    monkeypatch.setattr(state.runtime.auth, "container_id", "owner")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "fixture")
    monkeypatch.setattr(state, "snapshot_fetcher", fetch)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    return calls


@pytest.mark.parametrize("change", [{"host": "192.168.1.3"}, {"container_id": "other"}])
@pytest.mark.parametrize("restart", [False, True])
async def test_replacement_has_no_previous_inventory(monkeypatch, reads, change, restart):
    original = DeviceConfig(**AP, container_id="owner")
    await state.apply_config(original)
    previous = state.registry.get("one")
    if restart:
        state.registry.entries.clear()
        state.registry.state_snapshots.clear()
        state.persisted_state.clear()
        await state.restore_runtime_state()

    async def offline(host):
        raise OSError

    monkeypatch.setattr(state, "snapshot_fetcher", offline)
    await state.apply_config(original.model_copy(update=change), allow_unavailable=True)
    entry = state.registry.get("one")
    assert entry["tag_ids"] == [] and not entry["inventory_initialized"]
    assert not entry.get("last_good") and not entry["latest_state"]["stale"]
    assert "ap_tag_count" not in entry["latest_state"]
    with pytest.raises(HTTPException) as error:
        await state.refresh_entry(previous)
    assert error.value.status_code == 404


async def test_poll_removal_does_not_skip_sibling_or_next_tick(monkeypatch, reads):
    monkeypatch.setattr(state, "config_lock", asyncio.Lock())
    for name in ("one", "gone", "last"):
        await state.apply_config(DeviceConfig(id=name, host=f"{name}.local"))
        state.registry.get(name)["next_poll_at"] = 0
    reads.clear()
    tick = 0
    started = asyncio.Event()

    async def sleep(_):
        nonlocal tick
        tick += 1
        started.set()
        if tick == 2:
            state.registry.get("last")["next_poll_at"] = 0
        if tick > 2:
            raise asyncio.CancelledError

    # Queue a real removal while the poller is blocked on its first AP.
    first_lock = state.refresh_locks.setdefault("one", asyncio.Lock())
    monkeypatch.setattr(asyncio, "sleep", sleep)
    async with first_lock:
        poller = asyncio.create_task(state.poll_access_points())
        await asyncio.wait_for(started.wait(), timeout=2)
        await state.remove_config("gone")
        assert tick == 1
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(poller, timeout=2)
    assert reads == ["one.local", "last.local", "last.local"]


async def test_real_sdk_refresh_requires_fresh_data_from_every_ap(monkeypatch, reads):
    for name in ("one", "two"):
        await state.apply_config(DeviceConfig(id=name, host=f"{name}.local"))

    async def fetch(host):
        if host == "one.local":
            raise OSError
        return AccessPointSnapshot(())

    monkeypatch.setattr(state, "snapshot_fetcher", fetch)
    result = await state.starter.state.response(refresh=True, refresh_request_id="mixed")
    assert result["refresh"]["status"] == "failed" and not result["refresh"]["performed"]
    assert result["entries"]["one"]["latest_state"]["stale"]
    assert result["entries"]["two"]["latest_state"]["ap_tag_count"] == 0
    for name in ("one", "two"):
        await state.remove_config(name)
    result = await state.starter.state.response(refresh=True, refresh_request_id="empty")
    assert not result["refresh"]["performed"]


@pytest.mark.parametrize("route,body", [
    ("/config", {**AP, "containerId": "foreign"}),
    ("/config", {**AP, "integrationId": "foreign"}),
    ("/config/sync", {"container_id": "owner", "containerId": "foreign", "configs": [AP]}),
    ("/config/sync", {"container_id": "owner", "configs": [{**AP, "containerId": "foreign"}]}),
    ("/deconfigure", {"config_id": "one", "containerId": "foreign"}),
    ("/deconfigure", {"config_id": "one", "configId": "other"}),
    ("/discover", {"containerId": "foreign"}),
    ("/command", {"command": "refresh", "target": {"containerId": "foreign"}}),
])
async def test_raw_scope_before_mutation(reads, route, body):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = await client.post(route, headers=HEADERS, json=body)
    assert result.status_code in (400, 403, 422)
    assert not reads and not state.registry.ids()
    assert state.runtime.auth.resolve() == ("owner", "fixture")


async def test_provisioned_headers_required_before_auth_sync(reads, monkeypatch):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for headers in [
            {"X-PiPhi-Integration-Token": "fixture"},
            {**HEADERS, "X-Container-Id": "foreign"},
            [*HEADERS.items(), ("X-Container-Id", "foreign")],
            [*HEADERS.items(), ("X-PiPhi-Integration-Token", "other")],
        ]:
            result = await client.post("/config", headers=headers, json=AP)
            assert result.status_code in (401, 403)
            assert state.runtime.auth.resolve() == ("owner", "fixture")
        monkeypatch.delenv("PIPHI_CONTAINER_ID")
        assert (await client.get("/entities", headers=HEADERS)).status_code == 503
    assert not reads


@pytest.mark.parametrize("override", [
    {"container_id": "foreign"}, {"containerId": "foreign"}, {"integrationId": "foreign"},
    {"configs": [{**AP, "containerId": "foreign"}]},
])
async def test_startup_rejects_foreign_mounted_snapshot_before_probe(
    reads, monkeypatch, tmp_path, override
):
    mount = tmp_path / "configs.json"
    mount.write_text(json.dumps({"container_id": "owner", "configs": [AP], **override}))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(mount))
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[]))
    ) as core:
        await lifecycle.startup_sync(state.runtime, core)
    assert not reads and not state.registry.ids()


@pytest.mark.parametrize("row", [
    {"containerId": "foreign", "config_data": AP},
    {"config_data": {**AP, "integrationId": "foreign"}},
    {"config_data": {**AP, "container_id": "foreign"}},
    {"config_data": AP},
])
async def test_real_sdk_core_rows_are_scoped_before_projection(reads, row):
    def respond(request):
        assert request.headers["X-Container-Id"] == "owner"
        assert request.headers["X-PiPhi-Integration-Token"] == "fixture"
        return httpx.Response(200, json=[row])

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as core:
        await lifecycle.startup_sync(state.runtime, core)
        assert not core.event_hooks["response"]
    if row == {"config_data": AP}:
        assert reads == [AP["host"]]
        assert state.registry.get("one")["container_id"] == "owner"
    else:
        assert not reads and not state.registry.ids()


@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_unprovisioned_startup_never_reads_mount_or_core(reads, monkeypatch, missing):
    monkeypatch.delenv(missing)
    monkeypatch.setattr(state, "state_loader", lambda: pytest.fail("read local state"))
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: pytest.fail("called Core"))
    ) as core:
        await lifecycle.startup_sync(state.runtime, core)
    assert not reads


async def test_valid_sync_binds_implicit_owner_and_rejects_invalid_member(reads):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS
    ) as client:
        body = {"container_id": "owner", "configs": [AP]}
        assert (await client.post("/config/sync", json=body)).status_code == 200
        assert state.registry.get("one")["container_id"] == "owner"
        invalid = {**body, "configs": [{**AP, "host": "invalid"}]}
        assert (await client.post("/config/sync", json=invalid)).status_code == 422
        assert reads == [AP["host"]]


async def test_changed_provisioning_cannot_read_previous_owner(reads, monkeypatch):
    await state.apply_config(DeviceConfig(**AP, container_id="owner"))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "other")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        headers={**HEADERS, "X-Container-Id": "other"},
    ) as client:
        assert (await client.get("/state")).status_code == 503
