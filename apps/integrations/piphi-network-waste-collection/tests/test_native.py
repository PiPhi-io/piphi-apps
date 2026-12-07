from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from piphi_network_waste_collection import lifecycle, native, state
from piphi_network_waste_collection.app import create_app
from piphi_network_waste_collection.routes import config as config_routes

TOKEN = "synthetic-inbound-only"
HEADERS = {"X-PiPhi-Integration-Token": TOKEN}


@pytest.fixture
def native_mode(monkeypatch, tmp_path):
    monkeypatch.setenv(native.NATIVE_FLAG, "true")
    monkeypatch.setenv("PIPHI_ENV", "production")
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("PIPHI_SCHEDULE_DB_PATH", str(tmp_path / "schedule.sqlite3"))
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "ledger.sqlite3"))
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(tmp_path / "configs.json"))
    monkeypatch.setattr(state, "_clock", lambda: datetime(2026, 12, 2, 12, tzinfo=UTC))
    return tmp_path


def schedule(label="Recycling", timezone="UTC"):
    return {
        "id": "native-home", "schedule_timezone": timezone,
        "streams": [{"id": "recycling", "waste_type": label, "dates": ["2026-12-03"]}],
    }


def test_native_requires_launch_token_and_refuses_bypass(monkeypatch):
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    with pytest.raises(ValueError, match="TOKEN is required"):
        native.configure_environment()
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    with pytest.raises(ValueError, match="unauthenticated"):
        native.configure_environment()


@pytest.mark.parametrize("port", ["0", "65536", "invalid"])
def test_native_rejects_invalid_port(native_mode, monkeypatch, port):
    monkeypatch.setenv("PORT", port)
    with pytest.raises(ValueError, match="PORT"):
        native.configure_environment()


def test_native_environment_is_pull_only_with_host_owned_state(native_mode, monkeypatch):
    monkeypatch.setenv("PORT", "4205")
    assert native.configure_environment() == 4205
    assert native.pull_only()
    assert native_mode.is_dir()


def test_native_schedule_auth_timezone_identity_and_no_outbound_authority(native_mode, monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("native path attempted outbound authority or automatic restore")

    monkeypatch.setattr(lifecycle, "runtime_lifespan", forbidden)
    monkeypatch.setattr(lifecycle, "restore_configs", forbidden)
    monkeypatch.setattr(config_routes, "sync_runtime_auth_from_fastapi_payload", forbidden)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", forbidden)
    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/entities").status_code == 401
        assert client.get("/state", headers={"X-PiPhi-Integration-Token": "wrong"}).status_code == 401
        contract = client.get("/contract", headers=HEADERS).json()
        assert contract["outbound_telemetry"] is False
        assert contract["configuration_restore"] == "explicit_reapply"
        assert client.post("/config", headers=HEADERS, json=schedule()).status_code == 200
        entities = client.get("/entities", headers=HEADERS).json()
        assert entities["entities"][0]["id"] == "native-home:recycling"
        assert entities["commands"] == {}
        assert "refresh" not in entities["capabilities"]
        assert entities["entities"][0]["available_commands"] == []
        first = client.get("/state?refresh=true&refresh_request_id=first", headers=HEADERS).json()
        values = first["entries"]["native-home"]["latest_state"]
        assert values["source_status"] == "manual"
        assert values["days_until_collection"] == 1
        assert client.post("/config", headers=HEADERS, json=schedule("Renamed", "Pacific/Auckland")).status_code == 200
        assert client.get("/entities", headers=HEADERS).json()["entities"][0]["id"] == "native-home:recycling"
        second = client.get("/state?refresh=true&refresh_request_id=second", headers=HEADERS).json()
        assert second["entries"]["native-home"]["latest_state"]["days_until_collection"] == 0
        diagnostics = client.get("/diagnostics", headers=HEADERS).text
        assert TOKEN not in diagnostics and "Renamed" not in diagnostics and "2026-12-03" not in diagnostics
        invalid = schedule()
        invalid["streams"][0]["dates"] = ["not-a-date"]
        assert client.post("/config", headers=HEADERS, json=invalid).status_code == 422
        assert client.get("/entities", headers=HEADERS).json()["entities"][0]["name"] == "Renamed"


def test_native_disables_commands_events_discovery_sync_and_telemetry(native_mode):
    with TestClient(create_app(), headers=HEADERS) as client:
        for method, path in [
            ("POST", "/command"), ("POST", "/config/sync"), ("POST", "/telemetry"),
            ("GET", "/events"), ("GET", "/discover"), ("GET", "/openapi.json"),
        ]:
            assert client.request(method, path, json={} if method == "POST" else None).status_code == 404


def test_native_flag_never_accepts_development_auth_bypass(native_mode, monkeypatch):
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN")
    monkeypatch.setenv("PIPHI_ENV", "development")
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/entities").status_code == 503


def test_native_restart_needs_explicit_reapply_without_deleting_saved_schedule(native_mode):
    with TestClient(create_app(), headers=HEADERS) as client:
        assert client.post("/config", json=schedule()).status_code == 200
    assert state.schedule_store().load_all()
    state.registry.remove("native-home")  # model a fresh process registry
    with TestClient(create_app(), headers=HEADERS) as restarted:
        assert restarted.get("/entities").json()["entities"] == []
        assert state.schedule_store().load_all()
        assert restarted.post("/config", json=schedule()).status_code == 200
        assert restarted.post("/deconfigure", json={"config_id": "native-home"}).status_code == 200
        assert restarted.get("/entities").json()["entities"] == []


def test_native_read_reevaluates_manual_calendar_after_day_change(native_mode, monkeypatch):
    with TestClient(create_app(), headers=HEADERS) as client:
        assert client.post("/config", json=schedule()).status_code == 200
        before = client.get("/state").json()["entries"]["native-home"]["latest_state"]
        assert before["days_until_collection"] == 1
        monkeypatch.setattr(state, "_clock", lambda: datetime(2026, 12, 4, 12, tzinfo=UTC))
        after = client.get("/state").json()["entries"]["native-home"]["latest_state"]
        assert after["source_status"] == "manual"
        assert after["schedule_stale"] is True
        assert after.get("next_collection_date") is None


def test_native_deconfigure_after_restart_removes_only_selected_saved_schedule(native_mode):
    with TestClient(create_app(), headers=HEADERS) as client:
        assert client.post("/config", json=schedule()).status_code == 200
        other = {**schedule(), "id": "other-home"}
        assert client.post("/config", json=other).status_code == 200
    for config_id in list(state.registry.ids()):
        state.registry.remove(config_id)  # fresh process: saved but inactive

    with TestClient(create_app()) as restarted:
        assert restarted.get("/entities", headers=HEADERS).json()["entities"] == []
        assert restarted.post("/deconfigure", json={"config_id": "native-home"}).status_code == 401
        assert len(state.schedule_store().load_all()) == 2
        response = restarted.post("/deconfigure", headers=HEADERS, json={"config_id": "native-home"})
        assert response.status_code == 200
        assert [item["id"] for item in state.schedule_store().load_all()] == ["other-home"]
        assert restarted.get("/entities", headers=HEADERS).json()["entities"] == []
