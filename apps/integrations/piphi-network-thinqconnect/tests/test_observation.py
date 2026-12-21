import asyncio
import importlib
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from piphi_network_thinqconnect.app import app
from piphi_network_thinqconnect.contract.config import routes
from piphi_network_thinqconnect.lib.store import credential_store, registry

CONFIG = {
    "id": "sample", "device_id": "sim-thinq-ac", "device_type": "DEVICE_AIR_CONDITIONER",
    "country_code": "US", "access_token": "peer-token",
}
HEADERS = {"X-Container-Id": "runtime-456", "X-PiPhi-Integration-Token": "secret-token"}
NOW = 1_700_000_030
SAMPLE = "2023-11-14T22:13:20.125000+00:00"


@pytest.fixture
def lab(monkeypatch, provider_peer):
    sent = []
    status = provider_peer._snapshots[CONFIG["device_id"]]["status"]
    monkeypatch.setattr(routes, "wall_time", lambda: datetime.fromtimestamp(NOW, UTC), raising=False)
    monkeypatch.setattr(routes, "schedule_telemetry_delivery", lambda **kw: sent.append(kw))
    monkeypatch.setattr(routes, "start_device_poll_task", lambda **kw: None)
    registry.entries.clear()
    registry.state_snapshots.clear()
    credential_store.clear()
    with TestClient(app, headers=HEADERS) as client:
        yield client, status, sent
    registry.entries.clear()
    registry.state_snapshots.clear()
    credential_store.clear()


@pytest.mark.parametrize("fields", [
    {"timestamp": 1_700_000_000_125},
    {"timestamp": 1_700_000_000.125, "timestamp_unit": "s"},
    {"timestamp": "2023-11-14T23:13:20.125+01:00", "timestampMs": 1_700_000_000_125},
])
def test_source_time_reaches_measurement_and_state_once(lab, fields):
    client, status, sent = lab
    status.update(fields)
    assert client.post("/config", json=CONFIG).status_code == 200
    assert sent[0]["timestamp"] == SAMPLE
    assert sent[0]["units"]["temperature"] == "°C"
    assert not any("timestamp" in name for name in sent[0]["metrics"])
    state = client.get("/state").json()["entries"]["sample"]
    assert state["last_updated"] == SAMPLE
    assert state["latest_state"]["observed_at"] == SAMPLE
    assert state["latest_state"]["acquired_at"] == datetime.fromtimestamp(NOW, UTC).isoformat()
    repeat = client.get("/state?refresh=true&refresh_request_id=repeat").json()
    assert repeat["refresh"]["performed"] is False
    assert "observed_at" not in repeat["refresh"]
    assert len(sent) == 1
    status.clear()
    status.update(timestamp=NOW - 1, current_temperature_c=26)
    receipt = client.get("/state?refresh=true&refresh_request_id=next").json()["refresh"]
    assert receipt["observed_at"] == datetime.fromtimestamp(NOW - 1, UTC).isoformat()
    assert len(sent) == 2


@pytest.mark.parametrize("fields", [
    {}, {"diagnostics": {"timestamp": NOW}}, {"timestamp": NOW, "cached": True},
    {"timestamp": NOW, "source": "cache"}, {"timestamp": NOW, "online": False},
])
def test_unproven_cloud_state_is_local_only(lab, fields):
    client, status, sent = lab
    status.update(fields)
    assert client.post("/config", json={**CONFIG, "timestamp": NOW}).status_code == 200
    state = client.get("/state").json()["entries"]["sample"]
    assert state["latest_state"]["current_temperature_c"] == 23.5
    assert state["last_updated"] is None
    assert state["latest_state"]["stale"] is True
    assert state["latest_state"]["acquisition_status"] == "success"
    receipt = client.get("/state?refresh=true&refresh_request_id=manual").json()["refresh"]
    assert receipt["performed"] is False and "observed_at" not in receipt
    assert not sent


@pytest.mark.parametrize("bad", [
    {"timestamp": NOW + 1}, {"timestamp": NOW - 301}, {"timestamp": NOW - 31},
    {"timestamp": NOW - 30}, {"timestamp": NOW, "observedAt": NOW - 1},
    {"timestamp": NOW, "timestamp_unit": "ms"}, {"timestamp": NOW * 1_000_000},
    {"timestamp": True}, {"timestamp": None}, {"timestamp": "2023-11-14T22:13:20"},
    {"timestamp": NOW, "timestamp_source": "received_at"},
])
def test_bad_sample_never_replaces_last_good_or_resets_on_reconfigure(lab, bad):
    client, status, sent = lab
    status["timestamp"] = NOW - 30
    assert client.post("/config", json=CONFIG).status_code == 200
    before = deepcopy(registry.get("sample")["latest_state"])
    status.update(bad, current_temperature_c=99)
    assert client.get("/state?refresh=true").status_code == 503
    assert client.post("/config", json=CONFIG).status_code == 503
    after = registry.get("sample")["latest_state"]
    assert after["metrics"] == before["metrics"]
    assert after["observed_at"] == before["observed_at"]
    assert after["freshness"]["stale"] is True
    assert after["acquisition_status"] == "success"
    assert len(sent) == 1


def test_undated_refresh_preserves_dated_watermark(lab):
    client, status, sent = lab
    status["timestamp"] = NOW - 10
    assert client.post("/config", json=CONFIG).status_code == 200
    del status["timestamp"]
    status["current_temperature_c"] = 99
    entry = client.get("/state?refresh=true").json()["entries"]["sample"]
    assert entry["latest_state"]["current_temperature_c"] == 23.5
    assert entry["latest_state"]["stale"] is True
    status["timestamp"] = NOW - 11
    assert client.get("/state?refresh=true").status_code == 503
    assert len(sent) == 1


def test_state_ages_without_another_poll(lab, monkeypatch):
    client, status, sent = lab
    status["timestamp"] = NOW
    assert client.post("/config", json=CONFIG).status_code == 200
    monkeypatch.setattr(routes, "wall_time", lambda: datetime.fromtimestamp(NOW + 301, UTC))
    for path in ("/state", "/state?refresh_request_id=read"):
        state = client.get(path).json()["entries"]["sample"]["latest_state"]
        assert state["stale"] is True
        assert state["acquisition_status"] == "success"
    assert len(sent) == 1


@pytest.mark.parametrize("fields", [
    {"isStale": True}, {"online": "false"}, {"source": "cloud_cache"},
    {"timestampSource": "device", "timestamp_source": "status"},
])
def test_untrusted_provenance_cannot_send(lab, fields):
    client, status, sent = lab
    status.update(timestamp=NOW, **fields)
    assert client.post("/config", json=CONFIG).status_code in (200, 503)
    assert not sent


@pytest.mark.parametrize("fields, expected", [
    ({}, None), ({"operation": "UNKNOWN"}, None), ({"power": 0}, None),
    ({"operation": "OFF"}, False), ({"is_on": False}, False),
    ({"power": "ON"}, True), ({"operation": False}, False),
    ({"switch": 0}, None), ({"switch": 1}, None),
    ({"switch": True}, True), ({"switch": False}, False),
    ({"switch": 1, "is_on": False}, False), ({"switch": 0, "is_on": True}, True),
])
def test_switch_requires_explicit_evidence(lab, fields, expected):
    client, status, sent = lab
    status.clear()
    status.update(timestamp=NOW, current_temperature_c=0, **fields)
    assert client.post("/config", json=CONFIG).status_code == 200
    assert registry.get("sample")["latest_state"]["summary"]["is_on"] is expected
    metrics = sent[0]["metrics"]
    assert metrics["temperature"] == 0
    if expected is None:
        assert "switch" not in metrics
        assert "switch" not in client.get("/state").json()["entries"]["sample"]["latest_state"]
    else:
        assert metrics["switch"] is expected


def test_nested_clock_changes_are_not_sample_changes(lab):
    client, status, sent = lab
    sensor = {"timestampMs": 100, "temperature_c": 0}
    status.update(timestamp=NOW, diagnostics={"timestamp": 42, "sensors": [sensor]})
    assert client.post("/config", json=CONFIG).status_code == 200
    status["diagnostics"]["timestamp"] += 1
    sensor["timestampMs"] += 1
    assert client.get("/state?refresh=true").status_code == 200
    assert registry.get("sample")["latest_state"]["observation_status"] == "duplicate"
    assert sent[0]["metrics"]["diagnostics_sensors_0_temperature_c"] == 0
    assert not any("timestamp" in key for key in sent[0]["metrics"])
    sensor["temperature_c"] = 1
    assert client.get("/state?refresh=true").status_code == 503
    assert len(sent) == 1


def test_request_refresh_isolates_failure_and_replays_per_config(lab, provider_peer):
    client, status, sent = lab
    fridge = provider_peer._snapshots["sim-thinq-fridge"]["status"]
    status["timestamp"] = fridge["timestamp"] = NOW - 20
    assert client.post("/config", json=CONFIG).status_code == 200
    assert client.post("/config", json={
        **CONFIG, "id": "cold", "config_id": "kitchen",
        "device_id": "sim-thinq-fridge", "device_type": "DEVICE_REFRIGERATOR",
    }).status_code == 200
    status["timestamp"] = NOW + 1
    fridge["timestamp"] = NOW - 5
    url = "/state?refresh=true&refresh_request_id=batch"
    result = client.get(url).json()
    assert len(sent) == 3
    assert set(result["entries"]) == {"kitchen"}
    assert result["failures"]["sample"]["status_code"] == 503
    assert result["refresh"]["status"] == "partial"
    assert not result["refresh"]["performed"] and "observed_at" not in result["refresh"]
    entry = result["entries"]["kitchen"]
    assert entry["refresh"]["observed_at"] == entry["last_updated"] == datetime.fromtimestamp(NOW - 5, UTC).isoformat()
    assert entry["refresh"]["performed"] is True
    status["timestamp"] = NOW - 2
    fridge["timestamp"] = NOW - 1
    assert client.get(url).json() == result
    assert len(sent) == 3
    fresh = client.get(url + "2").json()
    assert fresh["refresh"]["performed"] is True
    for key, age in (("sample", 2), ("kitchen", 1)):
        assert fresh["entries"][key]["refresh"]["observed_at"] == datetime.fromtimestamp(NOW - age, UTC).isoformat()
    assert len(sent) == 5
    status["timestamp"] = NOW
    mixed = client.get(url + "3").json()
    assert mixed["refresh"]["status"] == "partial"
    duplicate = mixed["entries"]["kitchen"]["refresh"]
    assert duplicate["reason"] == "duplicate" and not duplicate["performed"]
    assert "observed_at" not in duplicate and "observed_at" not in mixed["refresh"]
    assert mixed["entries"]["sample"]["refresh"]["performed"] is True
    assert len(sent) == 6


def test_refresh_replay_requires_auth_and_same_config_generation(lab):
    client, status, sent = lab
    status["timestamp"] = NOW - 3
    assert client.post("/config", json=CONFIG).status_code == 200
    url = "/state?refresh=true&refresh_request_id=retry"
    status["timestamp"] += 1
    first = client.get(url).json()
    assert first["refresh"]["performed"] is True
    assert client.get(url, headers={"X-PiPhi-Integration-Token": "invalid"}).status_code == 401
    assert client.get(url).json() == first
    assert len(sent) == 2
    assert client.post("/config", json=CONFIG).status_code == 200
    status["timestamp"] += 1
    second = client.get(url).json()
    assert second["refresh"]["observed_at"] == datetime.fromtimestamp(NOW - 1, UTC).isoformat()
    assert len(sent) == 3


@pytest.mark.parametrize("boundary", ["batch", "worker"])
def test_refresh_generation_checked_before_provider_dispatch(lab, provider_peer, monkeypatch, boundary):
    client, status, sent = lab
    status["timestamp"] = NOW - 1
    assert client.post("/config", json=CONFIG).status_code == 200
    status["timestamp"] = NOW
    sent.clear()
    read = AsyncMock(wraps=provider_peer.fetch_device_snapshot)
    monkeypatch.setattr(provider_peer, "fetch_device_snapshot", read)
    router = importlib.import_module("piphi_network_thinqconnect.contract.state.router")

    def replace_account():
        registry.set("sample", {
            **registry.get("sample"), "refresh_generation": "replacement", "account_id": "other",
        })
        credential_store["sample"] = "replacement-token"

    # FIFO: enqueue replacement ahead of create_task or ahead of gather's workers.
    if boundary == "batch":
        capture = router._refresh_scope

        def capture_then_replace():
            scope = capture()
            monkeypatch.setattr(router, "_refresh_scope", capture)
            asyncio.get_running_loop().call_soon(replace_account)
            return scope

        monkeypatch.setattr(router, "_refresh_scope", capture_then_replace)
    else:
        dispatch = router._refresh_all_devices

        async def schedule_replacement(*args):
            asyncio.get_running_loop().call_soon(replace_account)
            return await dispatch(*args)

        monkeypatch.setattr(router, "_refresh_all_devices", schedule_replacement)

    response = client.get("/state?refresh=true&refresh_request_id=race")
    assert response.status_code == 409
    assert registry.get("sample")["account_id"] == "other"
    assert (read.await_count, len(sent)) == (0, 0)


def test_aged_replay_preserves_receipt_without_reading_again(lab, provider_peer, monkeypatch):
    client, status, sent = lab
    status["timestamp"] = NOW - 1
    assert client.post("/config", json=CONFIG).status_code == 200
    read = AsyncMock(wraps=provider_peer.fetch_device_snapshot)
    monkeypatch.setattr(provider_peer, "fetch_device_snapshot", read)
    status["timestamp"] = NOW
    url = "/state?refresh=true&refresh_request_id=historical"
    first = client.get(url).json()
    original = first["entries"]["sample"]
    assert original["latest_state"]["stale"] is False
    assert original["refresh"]["performed"] is True
    monkeypatch.setattr(routes, "wall_time", lambda: datetime.fromtimestamp(NOW + 301, UTC))
    replay = client.get(url).json()
    entry = replay["entries"]["sample"]
    assert entry["latest_state"]["stale"] is True
    assert entry["latest_state"]["freshness"]["stale"] is True
    assert entry["latest_state"]["observation_status"] == "stale_timestamp"
    assert entry["last_updated"] == original["last_updated"]
    assert entry["refresh"] == original["refresh"]
    assert replay["refresh"] == first["refresh"]
    assert read.await_count == 1 and len(sent) == 2
