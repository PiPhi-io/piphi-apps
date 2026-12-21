import os
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from piphi_network_met_no import lifecycle, state
from piphi_network_met_no.main import app

HEADERS = {"X-PiPhi-Integration-Token": "unit-token", "X-Container-Id": "unit"}
CONFIG = {"id": "one", "latitude": 60, "longitude": 10, "elevation_m": 1}
INSTALLED = "21754e63-6fcc-49b1-9ac2-0fe50ff00a76"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "unit")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "unit-token")
    monkeypatch.setattr(state.provider, "fetch", lambda **_: pytest.fail("provider access"))
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    yield
    for key in list(state.registry.ids()):
        state.registry.remove(key)


@pytest.mark.anyio
@pytest.mark.parametrize("source", ["config", "config/sync", "restore", "camel"])
async def test_managed_config_round_trip(monkeypatch, tmp_path, source):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    monkeypatch.setenv("PIPHI_MET_NO_STATE_PATH", str(tmp_path / "runtime.json"))
    monkeypatch.setattr(state, "_fetch_state", AsyncMock(return_value=({}, {}, "2026-01-01T00:00:00Z")))
    monkeypatch.setattr(state, "_schedule_telemetry", lambda *_: None)
    scope = {"container_id": "unit", "integration_id": INSTALLED,
             "containerId": "unit", "integrationId": INSTALLED}
    config = {**CONFIG, **scope, "config_id": "one", "configId": "one"}
    if source == "camel":
        source = "config/sync"
        scope = {"containerId": "unit", "integrationId": INSTALLED}
        config = {**CONFIG, **scope, "configId": "one"}
    headers = {**HEADERS, "X-Integration-Id": INSTALLED}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as api:
        if source == "restore":
            monkeypatch.setattr(state.RuntimeStore, "load", lambda _: {"entries": {"one": {"config": config}}})
            assert state.restore_persisted_state() == 1
        else:
            payload = config if source == "config" else {**scope, "schema_version": 1, "configs": [config]}
            assert (await api.post("/" + source, json=payload)).status_code == 200
        entry = state.registry.get("one")
        assert entry["integration_id"] == entry["config"]["integration_id"] == INSTALLED
        assert (await api.post("/deconfigure", json={"config_id": "two", "config": config})).status_code == 403
        assert state.registry.get("one") is entry
        removal = {"config_id": "one", "config": {**CONFIG, "config_id": "one",
                                                 "container_id": "unit", "integration_id": INSTALLED}}
        assert (await api.post("/deconfigure", json=removal)).status_code == 200
        assert not state.registry.ids()


@pytest.mark.anyio
async def test_nested_core_deconfigure_removes_location(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_MET_NO_STATE_PATH", str(tmp_path / "runtime.json"))
    state.registry.set("one", state.make_entry(state.DeviceConfig(**CONFIG)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as api:
        response = await api.post("/deconfigure", json={"config": {**CONFIG, "config_id": "one"}})
        assert response.status_code == 200 and not state.registry.ids()


def test_managed_restore_checks_snapshot_and_saved_identity(monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    config = {**CONFIG, "container_id": "unit", "integration_id": INSTALLED}
    saved = {"entries": {"one": {"config": config}}, "integrationId": "foreign"}
    monkeypatch.setattr(state.RuntimeStore, "load", lambda _: saved)
    assert state.restore_persisted_state() == 0
    del saved["integrationId"]
    for invalid in [{"integrationId": state.INTEGRATION_ID}, {"configId": "two"}, {"integration_id": None}]:
        saved["entries"]["one"]["config"] = {**config, **invalid}
        assert state.restore_persisted_state() == 0
    assert not state.registry.ids()


@pytest.mark.anyio
async def test_managed_rejects_ambiguous_or_package_scope(monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=HEADERS) as api:
        assert (await api.get("/state", headers={"X-Integration-Id": state.INTEGRATION_ID})).status_code == 403
        for bad in [{"integration_id": state.INTEGRATION_ID}, {"integration_id": INSTALLED, "integrationId": None},
                    {"config_id": "one", "configId": "two"}, {"integrationId": "other"}]:
            body = {"container_id": "unit", "configs": [CONFIG, {**CONFIG, **bad}]}
            assert (await api.post("/config/sync", json=body)).status_code == 403
        raw = '{"integration_id":"%s","integration_id":"%s"}' % (INSTALLED, INSTALLED)
        assert (await api.post("/config", content=raw)).status_code == 403


@pytest.mark.anyio
@pytest.mark.parametrize("missing", ["PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"])
async def test_unprovisioned_cannot_activate(monkeypatch, missing):
    monkeypatch.delenv(missing)
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.setattr(state, "_store", lambda: pytest.fail("restore attempted"))
    monkeypatch.setattr(lifecycle, "poll_forecasts", lambda: pytest.fail("polling activated"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/state", headers=HEADERS)).status_code == 503
    async with lifecycle.lifespan(app):
        pass
    assert state.restore_persisted_state() == 0


@pytest.mark.anyio
async def test_headers_raw_aliases_and_nested_scope_precede_dispatch():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for name in HEADERS:
            assert (await client.get("/state", headers=[*HEADERS.items(), (name, "other")])).status_code in (401, 403)
        conflicting = {**HEADERS, "X-PiPhi-Container-Id": "other"}
        assert (await client.get("/entities", headers=conflicting)).status_code == 403
        duplicate = b'{"config_id":"one","container_id":"other","container_id":"unit"}'
        assert (await client.post("/deconfigure", headers=HEADERS, content=duplicate)).status_code == 403
        assert (await client.get("/state", headers={"X-PiPhi-Integration-Token": "unit-token"})).status_code == 403
        for path, payload in [
            ("/command", {"command": "refresh", "target": {"containerId": "other"}}),
            ("/command", {"command": "refresh", "params": {"containerID": "other"}}),
            ("/config/sync", {"container_id": "unit", "internalToken": "other", "configs": []}),
            ("/deconfigure", {"config_id": "one", "integrationId": "other"}),
            ("/config", {**CONFIG, "container_id": "unit", "containerId": "other"}),
            ("/config/sync", {"container_id": "unit", "containerId": "other", "configs": []}),
            ("/config/sync", {"container_id": "unit", "configs": [CONFIG, {**CONFIG, "containerId": "other"}]}),
        ]:
            assert (await client.post(path, headers=HEADERS, json=payload)).status_code == 403
    assert not state.runtime.auth.container_id and not state.runtime.auth.internal_token


@pytest.mark.parametrize("scope", [{}, {"container_id": "unit", "containerId": "other"},
                                   {"container_id": "other"}, {"container_id": "unit", "integrationId": "other"}])
def test_foreign_persisted_scope_cannot_activate(monkeypatch, scope):
    store = state._store()
    saved = {"config": {**CONFIG, **scope}}
    monkeypatch.setattr(store, "load", lambda: {"entries": {"one": saved}})
    monkeypatch.setattr(state, "_store", lambda: store)
    assert state.restore_persisted_state() == 0
    assert not state.registry.ids()


def test_raw_restore_rejects_duplicate_scope_but_restores_bound_location(monkeypatch, tmp_path):
    monkeypatch.setenv("PIPHI_MET_NO_STATE_PATH", str(tmp_path / "runtime.json"))
    store = state._store()
    saved = {"config": {**CONFIG, "container_id": "unit"}, "state": {"connected": True}}
    store.save({"one": saved})
    raw = store.path.read_text()
    path = store.path
    if os.name == "nt":
        store.path = Mock(wraps=path)
        store.path.stat = Mock(return_value=Mock(st_mode=0o600))
    monkeypatch.setattr(state, "_store", lambda: store)
    duplicate = raw.replace('"container_id":', '"container_id":"foreign","container_id":')
    assert duplicate != raw
    path.write_text(duplicate)
    assert state.restore_persisted_state() == 0
    path.write_text(raw)
    assert state.restore_persisted_state() == 1
    assert state._state_for("one")["stale_reason"] == "restored_last_good"


@pytest.mark.anyio
async def test_foreign_sdk_scope_cannot_be_rebound(monkeypatch):
    monkeypatch.setattr(state.runtime.auth, "container_id", "other")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/entities", headers=HEADERS)).status_code == 503
    assert state.runtime.auth.container_id == "other"
