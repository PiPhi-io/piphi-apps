import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from piphi_network_steam import runtime
from piphi_network_steam.app import create_app
from piphi_network_steam.steam_client import SteamAPIError, SteamSnapshot

MANIFEST = json.loads((Path(__file__).parents[1] / "src/manifest.json").read_text())


@pytest.fixture
async def inventory(monkeypatch, core_headers):
    reads = []

    async def fetch(credentials):
        reads.append(credentials.steam_id)
        return SteamSnapshot(
            sampled_at="2026-09-08T00:01:00+00:00",
            state={
                "persona_name": "Player", "is_online": False, "steam_id": credentials.steam_id,
                "is_in_game": False, "library_visible": False,
                "owned_game_count": 0, "recent_game_count": 0,
                "total_playtime_minutes": 0, "recent_playtime_minutes": 0,
            },
        )

    monkeypatch.setattr(runtime.steam_client, "fetch_snapshot", fetch)
    monkeypatch.setattr(runtime, "schedule_telemetry_delivery", lambda **kwargs: None)
    monkeypatch.setattr(runtime, "schedule_event_delivery", lambda **kwargs: None)
    accounts = {"first": "76561198000000000", "second": "76561198000000001"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://test", headers=core_headers
    ) as client:
        assert (await client.get("/entities")).json()["entities"] == []
        try:
            for key, steam_id in accounts.items():
                configured = await client.post(
                    "/config", json={"id": key, "steam_id": steam_id, "web_api_key": "canary-key"}
                )
                assert configured.status_code == 200, configured.text
            response = await client.get("/entities")
            assert "canary-key" not in response.text
            body = response.json()
            assert len(body["entities"]) == 2
            rows = {row["config_id"]: row for row in body["entities"]}
            assert {key: row["device_id"] for key, row in rows.items()} == accounts
            row = rows["second"]
            assert row["id"] == "account:second"
            assert {"is_online", "refresh"} <= set(row["capabilities"])
            assert set(row["capabilities"]) <= MANIFEST["capabilities"].keys()
            action, = row["available_commands"]
            assert action["id"] == "refresh"
            assert action["args_schema"] == {}
            assert body["commands"] == MANIFEST["commands"]
            assert body["commands"]["refresh"]["args_schema"] == {}
            assert body["capabilities"] == MANIFEST["capabilities"]
            assert body["capabilities"]["refresh"]["kind"] == "action"
            assert MANIFEST["entity_mode"] == "dynamic" and MANIFEST["entities"] == []
            reads.clear()
            yield client, reads, row
        finally:
            for key in accounts:
                await runtime.remove_config(key)
        assert (await client.get("/entities")).json()["entities"] == []


def core_command(row):
    return {
        "command": "refresh", "args": {}, "entity_id": row["id"],
        "device_id": row["device_id"], "idempotency_key": str(uuid4()),
        "target": {"config_id": row["config_id"], "device_id": row["device_id"]},
    }


@pytest.mark.anyio
async def test_account_inventory_and_targeted_refresh(inventory):
    client, reads, row = inventory
    refreshed = await client.post("/command", json=core_command(row))
    assert refreshed.status_code == 200, refreshed.text
    assert reads == [row["device_id"]]
    assert (await client.get("/state")).json()["entries"]["second"]["device_id"] == row["device_id"]


@pytest.mark.anyio
@pytest.mark.parametrize("changes", [
    {"config_id": "first"}, {"device_id": "76561198000000000"},
    {"entity_id": "account:first"}, {"args": {"config_id": "first"}},
    {"args": {"device_id": "76561198000000000"}}, {"params": {"entity_id": "account:first"}},
    {"target": {"entity_id": "account:first"}}, {"target": {"config_id": "first"}},
    {"target": {"device_id": "76561198000000000"}}, {"target": "invalid"},
])
async def test_conflicting_command_never_reads_provider(inventory, changes):
    client, reads, row = inventory
    result = await client.post("/command", json={**core_command(row), **changes})
    assert result.status_code in {400, 404, 409, 422}
    assert not reads


@pytest.mark.anyio
async def test_immutable_account(inventory):
    client, reads, row = inventory
    swapped = await client.post("/config", json={
        "id": "second", "steam_id": "76561198000000002", "web_api_key": "replacement",
    })
    assert swapped.status_code == 409 and not reads
    assert row in (await client.get("/entities")).json()["entities"]


@pytest.mark.anyio
async def test_scoped_state(inventory):
    client, reads, row = inventory
    params = {"device_id": row["device_id"], "refresh": True, "refresh_request_id": "one"}
    for invalid in ({"device_id": "unknown"}, {"config_id": "first"}, {"device_id": ""}):
        result = await client.get("/state", params={**params, **invalid})
        assert result.status_code in {400, 404, 409} and not reads
    result = (await client.get("/state", params=params)).json()
    assert reads == [row["device_id"]]
    assert result["refresh"]["performed"] and result["refresh"]["request_id"] == "one"
    assert set(result["entries"]) == set(result["state"]) == {"second"}
    assert result["entries"]["second"]["device_id"] == row["device_id"]
    discovery = await client.post("/discover", json={
        "inputs": {"steam_id": row["device_id"], "web_api_key": "canary-key"},
    })
    assert discovery.json()["devices"][0]["device_id"] == row["device_id"]


@pytest.mark.anyio
async def test_failed_refresh_keeps_initial_device_identity(inventory, monkeypatch):
    client, reads, row = inventory
    cached = (await client.get("/state", params={"device_id": row["device_id"]})).json()
    assert set(cached["entries"]) == {"second"} and not reads
    assert cached["entries"]["second"]["device_id"] == row["device_id"]

    async def unavailable(credentials):
        reads.append(credentials.steam_id)
        raise SteamAPIError("offline")

    monkeypatch.setattr(runtime.steam_client, "fetch_snapshot", unavailable)
    result = await client.get("/state", params={
        "device_id": row["device_id"], "refresh": True, "refresh_request_id": "outage",
    })
    assert result.json()["refresh"]["performed"] is False
    assert result.json()["entries"]["second"]["device_id"] == row["device_id"]
    assert reads == [row["device_id"]]


@pytest.mark.anyio
async def test_removed_target_does_not_refresh_remaining_account(inventory):
    client, reads, row = inventory
    await runtime.remove_config("second")
    result = await client.post("/command", json=core_command(row))
    assert result.status_code == 404 and not reads
