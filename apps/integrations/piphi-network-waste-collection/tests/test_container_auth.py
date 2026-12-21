import json
import sqlite3
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient

from piphi_network_waste_collection import lifecycle, native, state
from piphi_network_waste_collection.app import create_app

TOKEN = "synthetic-launch-token"
OWNER = "waste-owner"
HEADERS = {"X-PiPhi-Integration-Token": TOKEN, "X-Container-Id": OWNER}
CONFIG = {
    "id": "home",
    "streams": [{"id": "paper", "waste_type": "Paper", "dates": ["2099-01-01"]}],
}


@pytest.fixture(autouse=True)
def container(monkeypatch):
    monkeypatch.delenv(native.NATIVE_FLAG, raising=False)
    monkeypatch.setenv("PIPHI_ENV", "development")
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", OWNER)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", "installed-id")
    monkeypatch.setattr(state.runtime.auth, "container_id", "")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    monkeypatch.setattr(state.runtime.process_state, "current_generation", None)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: pytest.fail("delivery"))


@pytest.mark.parametrize(("owner", "token"), [
    ("", ""), ("", TOKEN), (OWNER, ""), (" ", TOKEN), (OWNER, " "), ("a,b", TOKEN),
    (OWNER, "bad token"), (" wrong", TOKEN), (OWNER, "bad,token"),
])
def test_unprovisioned_never_bootstraps_polls_or_accepts_enrollment(monkeypatch, owner, token):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", owner)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", token)
    effects = []

    @asynccontextmanager
    async def observe(*args, **kwargs):
        effects.append("bootstrap")
        yield

    async def poll():
        effects.append("poll")

    monkeypatch.setattr(lifecycle, "runtime_lifespan", observe)
    monkeypatch.setattr(lifecycle, "poll_manual_schedules", poll)
    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/entities").status_code == 503
        assert client.post("/config", headers=HEADERS, json=CONFIG).status_code == 503
    assert not effects
    assert not state.registry.ids()
    assert not state.schedule_store().path.exists()
    assert not state.runtime.auth.internal_token


def test_container_requires_one_exact_token_and_owner_before_enrollment():
    client = TestClient(create_app())
    for headers, status in [
        ({}, 401),
        ({**HEADERS, "X-PiPhi-Integration-Token": "wrong"}, 401),
        ({"X-PiPhi-Integration-Token": TOKEN}, 403),
        ({**HEADERS, "X-Container-Id": "other"}, 403),
        ([*HEADERS.items(), ("x-container-id", OWNER)], 403),
        ([*HEADERS.items(), ("x-piphi-integration-token", TOKEN)], 401),
        ([*HEADERS.items(), ("x-container-id", "other")], 403),
        ([*HEADERS.items(), ("x-piphi-integration-token", "other")], 401),
    ]:
        assert client.post("/config", headers=headers, json=CONFIG).status_code == status
    assert not state.registry.ids()
    assert not state.schedule_store().path.exists()
    assert not state.runtime.auth.container_id
    assert not state.runtime.auth.internal_token


def test_raw_aliases_nested_scope_and_duplicate_json_block_effects():
    client = TestClient(create_app(), headers=HEADERS)
    foreign = {"container_id": OWNER, "containerId": "other"}
    snapshot = {"container_id": OWNER, "generation": 4}
    for route, body in [
        ("/config", {**CONFIG, **foreign}),
        ("/config", {**CONFIG, "container_id": "other", "containerId": OWNER}),
        ("/config", {**CONFIG, "container_id": None}),
        ("/config", {**CONFIG, "integrationId": "wrong-install"}),
        ("/config/sync", {**snapshot, "configs": [CONFIG, {**CONFIG, "id": "bad", **foreign}]}),
        ("/config/sync", {**snapshot, "internalToken": "foreign", "configs": [CONFIG]}),
        ("/command", {"command": "refresh", "target": {**foreign, "config_id": "home"}}),
        ("/deconfigure", {"config_id": "home", **foreign}),
        ("/deconfigure/home", {"target": foreign}),
        ("/discover", {"inputs": {"nested": [foreign]}}),
    ]:
        assert client.post(route, json=body).status_code == 403, route
    response = client.post(
        "/deconfigure", content='{"container_id":"other","container_id":"waste-owner","config_id":"home"}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 403
    assert client.get("/state?refresh=true&refresh_request_id=probe&containerId=foreign").status_code == 403
    assert not state.registry.ids()
    assert not state.schedule_store().path.exists()
    assert state.runtime.process_state.current_generation is None
    assert not state.runtime.auth.container_id
    assert not state.runtime.auth.internal_token


def test_valid_config_and_snapshot_bind_to_launch_without_request_enrollment():
    client = TestClient(create_app(), headers=HEADERS)
    configured = client.post("/config", json=CONFIG)
    assert configured.status_code == 200
    assert configured.json()["container_id"] == OWNER
    assert state.registry.get("home")["container_id"] == OWNER
    sync = client.post("/config/sync", json={
        "container_id": OWNER, "containerId": OWNER, "generation": 7,
        "configs": [{**CONFIG, "id": "new", "integration_id": "installed-id"}],
    })
    assert sync.status_code == 200
    assert state.registry.ids() == ["new"]
    assert state.registry.get("new")["container_id"] == OWNER
    assert not state.runtime.auth.container_id
    assert not state.runtime.auth.internal_token
    denied = client.post("/deconfigure/new", json={"containerId": "other"})
    assert denied.status_code == 403
    assert state.registry.ids() == ["new"]
    assert client.post("/deconfigure/new").status_code == 200


def test_stale_sdk_credentials_cannot_be_reenrolled(monkeypatch):
    monkeypatch.setattr(state.runtime.auth, "container_id", "foreign")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "stale")
    client = TestClient(create_app(), headers=HEADERS)
    assert client.post("/config", json=CONFIG).status_code == 503
    assert state.runtime.auth.container_id == "foreign"
    assert state.runtime.auth.internal_token == "stale"
    assert not state.registry.ids()


def test_valid_boot_only_restores_owned_schedules():
    store = state.schedule_store()
    store.migrate()
    for name, owner in (("home", OWNER), ("foreign", "other"), ("unbound", None)):
        store.save(name, {**CONFIG, "id": name, "container_id": owner}, "2026-01-01")
    with TestClient(create_app(), headers=HEADERS) as client:
        assert state.runtime.auth.container_id == OWNER
        assert state.runtime.auth.internal_token == TOKEN
        assert client.get("/entities").status_code == 200
        assert state.registry.ids() == ["home"]
    assert len(store.load_all()) == 3


@pytest.mark.parametrize("invalid", [
    '{"id":"different"}',
    '{"configId":"different"}',
    '{"config_id":"bad","configId":"different"}',
    '{"config_id":"different","config_id":"bad"}',
    '{"container_id":"foreign","container_id":"waste-owner"}',
    '{"metadata":[{"containerId":"foreign","container_id":"waste-owner"}]}',
    '{"metadata":[{"containerId":"foreign","containerId":"waste-owner"}]}',
    '{"target":{"integrationId":"foreign"}}',
    '{"target":{"internalToken":"untrusted"}}',
    '{"streams":[]}',
    '[]',
    '{broken',
])
def test_restore_checks_raw_scope_and_row_key_before_activation(invalid):
    store = state.schedule_store()
    store.migrate()
    # A device-local id can differ from the effective Core config ID.
    store.save("valid", {**CONFIG, "configId": "valid", "containerId": OWNER}, "2026-01-01")
    if invalid.endswith("}"):
        base = {**CONFIG, "id": "bad", "container_id": OWNER}
        # Keep duplicate JSON members intact; replace ordinary fixture defaults.
        for key in ("id", "container_id", "streams"):
            if invalid.startswith('{"' + key + '":'):
                del base[key]
        invalid = json.dumps(base)[:-1] + "," + invalid[1:]
    with sqlite3.connect(store.path) as db:
        db.execute("INSERT INTO schedules(config_id, payload, updated_at) VALUES ('bad', ?, 'original')", (invalid,))
        before = db.execute("SELECT * FROM schedules ORDER BY config_id").fetchall()
    with TestClient(create_app(), headers=HEADERS) as client:
        assert client.get("/entities").status_code == 200
        assert state.registry.ids() == ["valid"]
        assert state.registry.get("valid")["container_id"] == OWNER
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT * FROM schedules ORDER BY config_id").fetchall() == before
