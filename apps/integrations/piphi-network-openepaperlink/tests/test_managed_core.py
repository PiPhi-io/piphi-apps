import asyncio
import json
import os
from pathlib import Path

import httpx
import pytest

from piphi_network_openepaperlink import lifecycle, state
from piphi_network_openepaperlink.ap import AccessPointSnapshot, TagObservation, fetch_snapshot
from piphi_network_openepaperlink.main import app
from piphi_network_openepaperlink.schemas import DeviceConfig
from piphi_network_openepaperlink.settings import INTEGRATION_ID

pytestmark = pytest.mark.anyio
INSTALL = "9c883715-09df-4d38-9ba0-efc935a402dd"
OWNER = "8787583b-4601-45d0-85c2-227563698e7e"
KEY = "6d059eb6-f285-4178-98d2-6896dc0826b1"
AP = {
    "host": "192.168.1.2", "id": KEY, "config_id": KEY,
    "container_id": OWNER, "integration_id": INSTALL,
}
SNAPSHOT = {
    "schema_version": 1, "container_id": OWNER, "integration_id": INSTALL,
    "driver_pid": 123, "generation": 7, "reason": "startup",
    "configs": [{**AP, "device_id": KEY, "configId": KEY,
                 "containerId": OWNER, "integrationId": INSTALL}],
    "deleted_config_ids": [],
}


@pytest.fixture
async def managed(monkeypatch):
    monkeypatch.setenv("PIPHI_RUNTIME_MODE", "managed")
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALL)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", OWNER)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "fixture")
    state.runtime.auth.update(container_id=OWNER, internal_token="fixture")
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)

    async def fetch(host):
        return AccessPointSnapshot((TagObservation("0011223344556677", 1),))

    monkeypatch.setattr(state, "snapshot_fetcher", fetch)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime",
        headers={"X-Container-Id": OWNER, "X-PiPhi-Integration-Token": "fixture"},
    ) as client:
        yield client


async def test_managed_uuid_config_sync_and_nested_deconfigure(managed):
    assert (await managed.post("/config", json=AP)).status_code == 200
    assert state.registry.get(KEY)["integration_id"] == INSTALL
    assert (await managed.post("/config/sync", json=SNAPSHOT)).status_code == 200
    assert state.config_sync.get_current_generation() == 7
    for bad in (INTEGRATION_ID, OWNER):
        assert (await managed.post("/config", json={**AP, "integration_id": bad})).status_code == 403
        snapshot = {**SNAPSHOT, "integrationId": bad}
        assert (await managed.post("/config/sync", json=snapshot)).status_code == 403
    assert state.registry.ids() == [KEY]
    result = await managed.post("/deconfigure", json={"config": AP})
    assert result.status_code == 200 and result.json()["removed"]
    assert not state.registry.ids() and not state.persisted_state


async def test_managed_startup_checks_uuid_before_ap_probe(managed, monkeypatch):
    calls = []

    async def fetch(host):
        calls.append(host)
        return AccessPointSnapshot(())

    monkeypatch.setattr(state, "snapshot_fetcher", fetch)
    mount = Path(os.environ["PIPHI_CONFIG_SNAPSHOT_PATH"])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[]))
    ) as core:
        for bad in ({"integration_id": OWNER}, {"configs": [{**AP, "integrationId": OWNER}]}):
            mount.write_text(json.dumps({**SNAPSHOT, **bad}))
            await lifecycle.startup_sync(state.runtime, core)
            assert not calls
        mount.write_text(json.dumps(SNAPSHOT))
        await lifecycle.startup_sync(state.runtime, core)
    assert calls == [AP["host"]]
    assert state.registry.get(KEY)["integration_id"] == INSTALL


async def test_installation_change_requires_restart_and_new_baseline(managed, monkeypatch):
    assert (await managed.post("/config", json=AP)).status_code == 200
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", KEY)
    assert (await managed.get("/entities")).status_code == 503

    async def offline(host):
        raise OSError

    monkeypatch.setattr(state, "snapshot_fetcher", offline)
    row = {
        "config_id": KEY, "container_id": OWNER, "integration_id": KEY,
        "config_data": {**AP, "integration_id": KEY},
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=[row]))
    ) as core:
        await lifecycle.startup_sync(state.runtime, core)
    assert state.registry.get(KEY)["tag_ids"] == []
    assert not state.registry.get(KEY)["latest_state"]["stale"]
    assert (await managed.get("/entities")).status_code == 200


async def test_nested_removal_legacy_and_conflicting_targets(managed, monkeypatch):
    # Exercise the removal boundary independently of the installed UUID check.
    monkeypatch.delenv("PIPHI_INTEGRATION_ID")
    config = {**AP, "integration_id": INTEGRATION_ID}
    await state.apply_config(DeviceConfig(**config))
    await state.apply_config(DeviceConfig(id="other", host="192.168.1.3"))
    path = "/deconfigure/{config_id}"
    assert any(
        item["name"] == "config_id" and item["in"] == "path"
        for item in app.openapi()["paths"][path]["post"].get("parameters", [])
    )
    conflict = await managed.post("/deconfigure/other", json={"config": config})
    assert conflict.status_code == 422
    for body in [
        {}, {"config": {}}, {"config_id": " "}, {"config": {"id": 1}},
        {"config_id": KEY, "config": {**config, "containerId": "foreign"}},
        {"config_id": KEY, "config": {**config, "integrationId": "foreign"}},
        {"config_id": KEY, "config": {**config, "configId": "other"}},
        {"config_id": "other", "config": config},
        {"config": {**config, "id": "other"}},
    ]:
        assert (await managed.post("/deconfigure", json=body)).status_code in (400, 403, 422)
        assert state.registry.ids() == [KEY, "other"]
    result = await managed.post("/deconfigure", json={"config": config})
    assert result.status_code == 200 and result.json()["removed"]
    assert state.registry.ids() == ["other"]


@pytest.mark.parametrize("poll", [False, True])
async def test_deep_ap_json_does_not_starve_sibling_or_recovery(managed, monkeypatch, poll):
    for key, host in (("broken", "192.168.1.2"), ("healthy", "192.168.1.3")):
        await state.apply_config(DeviceConfig(id=key, host=host))
        state.registry.get(key)["next_poll_at"] = 0
    calls = []

    def respond(request):
        calls.append(request.url.host)
        if len(calls) == 1:
            return httpx.Response(200, content=b"[" * 3000 + b"]" * 3000)
        return httpx.Response(200, json={"tags": []})

    async def fetch(host):
        return await fetch_snapshot(host, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(state, "snapshot_fetcher", fetch)
    if poll:
        ticks = 0

        async def sleep(_):
            nonlocal ticks
            ticks += 1
            if ticks == 2:
                raise asyncio.CancelledError

        monkeypatch.setattr(asyncio, "sleep", sleep)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(state.poll_access_points(), timeout=2)
    else:
        result = await state.starter.state.response(refresh=True, refresh_request_id="first")
        assert result["refresh"]["status"] == "failed"
    assert calls == ["192.168.1.2", "192.168.1.3"]
    assert state.registry.get("broken")["latest_state"]["stale"]
    assert state.registry.get("healthy")["latest_state"]["ap_tag_count"] == 0
    result = await state.starter.state.response(refresh=True, refresh_request_id="again")
    assert result["refresh"]["status"] == "refreshed"
    assert not state.registry.get("broken")["latest_state"]["stale"]
