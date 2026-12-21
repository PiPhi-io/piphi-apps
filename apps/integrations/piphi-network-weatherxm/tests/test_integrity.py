from datetime import UTC, datetime, timedelta

import httpx
import pytest

from piphi_network_weatherxm import state
from piphi_network_weatherxm.main import app

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(core_headers, monkeypatch):
    monkeypatch.setattr(state.registry, "entries", {})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime", headers=core_headers
    ) as peer:
        yield peer
    await state.shutdown()


@pytest.mark.parametrize("missing", [
    ("PIPHI_CONTAINER_ID",), ("PIPHI_INTEGRATION_INTERNAL_TOKEN",),
    ("PIPHI_CONTAINER_ID", "PIPHI_INTEGRATION_INTERNAL_TOKEN"),
])
async def test_first_caller_cannot_provision_runtime(client, monkeypatch, missing):
    for name in missing:
        monkeypatch.delenv(name)
    assert (await client.post("/discover", json={})).status_code == 503
    assert (await client.post("/config", json={"id": "a", "station_id": "s"})).status_code == 503
    assert not state.registry.entries
    assert (await client.get("/health")).status_code == 200


@pytest.mark.parametrize("header", ["X-Container-Id", "X-PiPhi-Integration-Token"])
async def test_auth_runs_before_body_validation_or_mutation(client, header):
    await client.post("/config", json={"id": "a", "station_id": "s"})
    client.headers[header] = "wrong"
    assert (await client.post("/config/sync", content=b"invalid")).status_code == 401
    assert (await client.post("/deconfigure/a")).status_code == 401
    del client.headers[header]
    assert (await client.get("/state")).status_code == 401
    assert state.registry.get("a")


async def test_payload_identity_cannot_override_provisioning(client):
    item = {"id": "a", "station_id": "s", "containerId": "other"}
    assert (await client.post("/config", json=item)).status_code == 403
    snapshot = {"container_id": "worker-a", "configs": [item]}
    assert (await client.post("/config/sync", json=snapshot)).status_code == 403
    assert not state.registry.entries


async def test_core_snapshot_binds_telemetry_scope(client, weather, isolated_delivery):
    snapshot = {"container_id": "worker-a", "generation": 1, "configs": [{
        "id": "a", "config_id": "a", "configId": "a", "station_id": "roof",
        "api_token": "test-provider", "container_id": "worker-a", "containerId": "worker-a",
    }]}
    response = await client.post("/config/sync", json=snapshot)
    assert response.status_code == 200
    assert isolated_delivery[0]["container_id"] == "worker-a"
    assert isolated_delivery[0]["auth_context"].resolve(container_id="worker-a") == ("worker-a", "test-only-token")


async def test_reused_key_never_replays_another_stations_success(client, weather):
    await configure(client)
    await client.post("/config", json={"id": "b", "station_id": "garden"})
    headers = {"X-PiPhi-Idempotency-Key": "same-key-different-station"}
    first = await client.post("/command", json={"command": "refresh", "config_id": "a"}, headers=headers)
    assert first.status_code == 200
    second = await client.post("/command", json={"command": "refresh", "config_id": "b"}, headers=headers)
    assert second.status_code == 503


async def test_provider_failure_does_not_refresh_or_republish(client, weather, isolated_delivery, monkeypatch):
    await configure(client)

    async def outage(*args, **kwargs):
        raise httpx.ConnectError("private peer error")

    monkeypatch.setattr(httpx.AsyncClient, "get", outage)
    result = await client.post("/command", json={"command": "refresh", "config_id": "a"})
    assert result.status_code == 503
    assert "private" not in result.text
    assert state.registry.get("a")["latest_state"]["available"] is False
    assert len(isolated_delivery) == 2


@pytest.mark.parametrize("path", ["/events/example", "/events/device/a/example",
                                  "/telemetry/example", "/telemetry/device/a/example"])
async def test_production_has_no_examples(client, path):
    await client.post("/config", json={"id": "a", "station_id": "s"})
    assert (await client.post(path)).status_code == 404


@pytest.fixture
def weather(monkeypatch):
    current = {"timestamp": (datetime.now(UTC) - timedelta(seconds=5)).isoformat(), "temperature": 0}

    async def get(self, url, **kwargs):
        return httpx.Response(200, request=httpx.Request("GET", url),
                              json={"id": "roof", "current_weather": current})

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    return current


async def configure(client):
    response = await client.post("/config", json={
        "id": "a", "device_id": "sensor", "station_id": "roof", "api_token": "test-provider"
    })
    assert response.status_code == 200


async def test_telemetry_uses_observation_time_and_requires_weather(client, weather, isolated_delivery):
    await configure(client)
    assert isolated_delivery[0].get("timestamp") == weather["timestamp"]
    assert isolated_delivery[0]["metrics"]["temperature_c"] == 0
    weather.pop("temperature")
    response = await client.post("/command", json={"command": "refresh", "config_id": "a"})
    assert response.status_code == 503
    assert len(isolated_delivery) == 2


async def test_stale_read_does_not_publish_or_succeed(client, weather, isolated_delivery):
    weather["timestamp"] = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    await configure(client)
    assert not isolated_delivery
    assert state.registry.get("a")["latest_state"].get("last_success_at") is None
    for payload in ({"command": "refresh", "config_id": "a"}, {"command": "sync_cloud"}):
        assert (await client.post("/command", json=payload)).status_code == 503
    assert not isolated_delivery


async def test_core_paired_sync_reads_only_named_station(client, monkeypatch, isolated_delivery):
    reads = []

    async def get(self, url, **kwargs):
        station = url.rsplit("/", 1)[-1]
        reads.append(station)
        return httpx.Response(200, request=httpx.Request("GET", url), json={
            "id": station, "current_weather": {"temperature": 12, "timestamp": datetime.now(UTC).isoformat()},
        })

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    await configure(client)
    other = {"id": "b", "device_id": "other", "station_id": "garden", "api_token": "test-provider"}
    assert (await client.post("/config", json=other)).status_code == 200
    reads.clear()
    isolated_delivery.clear()
    command = {
        "command": "sync_cloud", "device_id": "sensor", "entity_id": None, "args": {},
        "target": {"config_id": "a", "device_id": "sensor"},
    }
    response = await client.post("/command", json=command)
    assert response.status_code == 200
    assert response.json()["config_id"] == "a"
    assert response.json()["device_id"] == "sensor"
    assert reads == ["roof"]
    assert [item["device_id"] for item in isolated_delivery] == ["sensor", "sensor"]
    for target in ({"config_id": "a"}, {"config_id": "b", "device_id": "sensor"},
                   {"config_id": None, "device_id": None}, {}):
        bad = {"command": "sync_cloud", "target": target}
        assert (await client.post("/command", json=bad)).status_code in (400, 404)
    assert reads == ["roof"]


@pytest.mark.parametrize("minutes", [5, 90])
@pytest.mark.parametrize("reconfigure", [False, True])
async def test_older_observation_preserves_last_good(client, weather, isolated_delivery, minutes, reconfigure):
    await configure(client)
    good = dict(state.registry.get("a")["latest_state"])
    weather.update(temperature=99, timestamp=(datetime.now(UTC) - timedelta(minutes=minutes)).isoformat())
    if reconfigure:
        await configure(client)
    else:
        response = await client.post("/command", json={"command": "refresh", "config_id": "a"})
        assert response.status_code == 503
    snapshot = state.registry.state_snapshots["a"]["state"]
    assert snapshot["available"] is False and snapshot["stale"] is True
    for field in ("temperature_c", "source_observed_at", "latest_timestamp", "last_success_at"):
        assert snapshot[field] == good[field]
    assert state.registry.get("a")["last_success_at"] == good["last_success_at"]
    assert len(isolated_delivery) == 2
    weather.update(temperature=13, timestamp=datetime.now(UTC).isoformat())
    assert (await client.post("/command", json={"command": "refresh", "config_id": "a"})).status_code == 200
    assert state.registry.get("a")["latest_state"]["temperature_c"] == 13
    assert len(isolated_delivery) == 4


async def test_command_identity_checked_before_fetch(client, weather, isolated_delivery):
    await configure(client)
    for target in ({"device_id": "wrong"}, {"config_id": "other"}, {"entity_id": "wrong"},
                   {"station_id": "other"}, {"container_id": "other"}):
        response = await client.post("/command", json={"command": "refresh", "config_id": "a", "target": target})
        assert response.status_code >= 400
    assert len(isolated_delivery) == 2
    response = await client.post("/command", json={"command": "refresh", "target": {"entity_id": "sensor"}})
    assert response.status_code == 200
    assert response.json()["config_id"] == "a"
    assert response.json()["device_id"] == "sensor"
    assert len(isolated_delivery) == 4


async def test_empty_or_partially_failed_sync_cannot_succeed(client, weather):
    assert (await client.post("/command", json={"command": "sync_cloud"})).status_code == 404
    await configure(client)
    await client.post("/config", json={"id": "b", "station_id": "garden"})
    assert (await client.post("/command", json={"command": "sync_cloud"})).status_code == 503
    assert (await client.post("/command", json={"command": "refresh", "config_id": "b"})).status_code == 503
