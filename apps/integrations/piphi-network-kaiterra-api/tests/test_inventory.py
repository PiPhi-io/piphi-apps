import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from conftest import RUNTIME_HEADERS

from piphi_network_kaiterra_api import state
from piphi_network_kaiterra_api.kaiterra import KaiterraDeviceMetadata, KaiterraReading
from piphi_network_kaiterra_api.main import app

MANIFEST = json.loads((Path(__file__).parents[1] / "src/manifest.json").read_text())


@pytest.fixture
async def inventory(monkeypatch):
    reads = []
    first = "46048117-86a7-488e-9c58-708f3470ee11"
    second = "46048117-86a7-488e-9c58-708f3470ee12"

    class Provider:
        async def latest_reading(self, udid):
            reads.append(udid)
            now = datetime.now(UTC)
            return KaiterraReading(
                metrics={"co2_ppm": 500} if udid == first else {"temperature_c": 0},
                units={}, latest_timestamp=now.isoformat(), latency_ms=1, observed_at=now,
                metric_times={("co2_ppm" if udid == first else "temperature_c"): now},
            )

        async def device_metadata(self, udid):
            return KaiterraDeviceMetadata("Office", "SE-100", "1.0")

        async def close(self):
            pass

    monkeypatch.setattr(state.runtime_data, "client_factory", lambda **kwargs: Provider())
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=RUNTIME_HEADERS
    ) as client:
        assert (await client.get("/entities")).json()["entities"] == []
        try:
            for key, udid in (("first", first), ("second", second)):
                configured = await client.post("/config", json={
                    "id": key, "device_udid": udid, "api_key": "canary-key",
                })
                assert configured.status_code == 200, configured.text
            response = await client.get("/entities")
            assert all(value not in response.text for value in (first, second, "canary-key"))
            body = response.json()
            assert len(body["entities"]) == 2
            rows = {row["config_id"]: row for row in body["entities"]}
            assert "co2_ppm" in rows["first"]["capabilities"]
            row = rows["second"]
            assert row["id"] == row["device_id"] == state.registry.get("second")["device_id"]
            assert row["id"] != rows["first"]["id"]
            assert set(row["capabilities"]) == {
                "temperature_c", "connected", "available", "stale", "refresh", "sync_cloud",
            }
            assert body["capabilities"] == MANIFEST["capabilities"]
            assert body["commands"] == MANIFEST["commands"]
            assert MANIFEST["entity_mode"] == "dynamic" and MANIFEST["entities"] == []
            actions = {item["id"]: item for item in row["available_commands"]}
            assert set(actions) == {"refresh", "sync_cloud"}
            for name, action in actions.items():
                assert body["capabilities"][name]["kind"] == "action"
                assert action["args_schema"] == body["commands"][name]["args_schema"] == {}
            reads.clear()
            yield client, reads, row, second
        finally:
            for key in ("first", "second"):
                await state.remove_config(key)
        assert (await client.get("/entities")).json()["entities"] == []


def core_command(row, name):
    return {
        "command": name, "entity_id": row["id"], "device_id": row["device_id"], "args": {},
        "target": {"config_id": row["config_id"], "device_id": row["device_id"]},
        "idempotency_key": str(uuid4()),
    }


@pytest.mark.anyio
@pytest.mark.parametrize("name", ["refresh", "sync_cloud"])
async def test_inventory_targets_exact_config(inventory, name):
    client, reads, row, second = inventory
    payload = core_command(row, name)
    invalid = await client.post("/command", json={**payload, "args": {"force": True}})
    assert invalid.status_code == 400 and not reads
    result = await client.post("/command", json=payload)
    assert result.status_code == 200, result.text
    assert reads == [second]


@pytest.mark.anyio
@pytest.mark.parametrize("changes", [
    {"config_id": "first"}, {"device_id": "unknown"}, {"entity_id": "unknown"},
    {"target": {"config_id": "first"}}, {"target": {"device_id": "unknown"}},
    {"target": {"entity_id": "unknown"}}, {"target": "bad"},
    {"args": {"config_id": "first"}}, {"params": {"device_id": "unknown"}},
])
async def test_conflicting_command_never_reads_provider(inventory, changes):
    client, reads, row, _ = inventory
    result = await client.post("/command", json={**core_command(row, "refresh"), **changes})
    assert result.status_code in {400, 404, 409, 422} and not reads


@pytest.mark.anyio
@pytest.mark.parametrize("target", [
    {"device_id": "unknown"}, {"entity_id": "unknown"}, {"config_id": "unknown"},
    {"device_id": ""}, {"unexpected": "unknown"}, "bad",
])
async def test_unknown_sync_target_cannot_become_global(inventory, target):
    client, reads, _, _ = inventory
    result = await client.post("/command", json={"command": "sync_cloud", "target": target})
    assert result.status_code in {400, 404, 409, 422} and not reads


@pytest.mark.anyio
async def test_only_untargeted_sync_reads_all(inventory):
    client, reads, row, second = inventory
    result = await client.post("/command", json={"command": "sync_cloud"})
    assert result.status_code == 200
    assert reads == ["46048117-86a7-488e-9c58-708f3470ee11", second]
    reads.clear()
    await state.remove_config("second")
    result = await client.post("/command", json=core_command(row, "sync_cloud"))
    assert result.status_code == 404 and not reads


@pytest.mark.anyio
async def test_discovery_uses_inventory_identity(inventory):
    client, _, row, second = inventory
    response = await client.post("/discover", json={"inputs": {"device_udid": second}})
    assert response.json()["devices"][0]["device_id"] == row["device_id"]
    assert second not in response.text


@pytest.mark.anyio
async def test_scoped_state(inventory):
    client, reads, row, second = inventory
    cached = (await client.get("/state", params={"device_id": row["device_id"]})).json()
    assert set(cached["entries"]) == {"second"} and not reads
    params = {"device_id": row["device_id"], "refresh": True, "refresh_request_id": "one"}
    for invalid in ({"device_id": "unknown"}, {"config_id": "first"}, {"device_id": ""}):
        result = await client.get("/state", params={**params, **invalid})
        assert result.status_code in {400, 404, 409} and not reads
    result = (await client.get("/state", params=params)).json()
    assert reads == [second]
    assert result["refresh"]["performed"] and result["refresh"]["request_id"] == "one"
    assert set(result["entries"]) == {"second"}
    assert result["entries"]["second"]["device_id"] == row["device_id"]
