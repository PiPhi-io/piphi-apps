import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import HTTPException

from piphi_network_steam import lifespan, runtime
from piphi_network_steam.app import create_app
from piphi_network_steam.steam_client import SteamSnapshot


@pytest.fixture
async def account(monkeypatch, core_headers):
    reads = []

    async def fetch(credentials):
        reads.append(credentials.steam_id)
        return SteamSnapshot(
            sampled_at="2026-09-08T00:01:00+00:00",
            state={
                "persona_name": "Private", "is_online": False, "is_in_game": False,
                "owned_game_count": 0, "recent_game_count": 0,
                "total_playtime_minutes": 0, "recent_playtime_minutes": 0,
            },
        )

    monkeypatch.setattr(lifespan, "startup_sync", AsyncMock())
    monkeypatch.setattr(runtime.steam_client, "fetch_snapshot", fetch)
    monkeypatch.setattr(runtime, "schedule_event_delivery", lambda **kwargs: None)
    monkeypatch.setattr(runtime, "schedule_telemetry_delivery", lambda **kwargs: None)
    app = create_app()
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=core_headers
    ) as client:
        result = await client.post("/config", json={
            "id": "private", "steam_id": "76561198000000000", "web_api_key": "synthetic",
        })
        assert result.status_code == 200
        reads.clear()
        yield client, reads


@pytest.mark.anyio
@pytest.mark.parametrize("variable,header", [
    ("PIPHI_CONTAINER_ID", "X-Container-Id"),
    ("PIPHI_INTEGRATION_INTERNAL_TOKEN", "X-PiPhi-Integration-Token"),
])
async def test_replacement_cannot_refresh_cached_account(
    account, core_headers, monkeypatch, variable, header
):
    client, reads = account
    monkeypatch.setenv(variable, "replacement")
    client.headers[header] = "replacement"
    command = await client.post("/command", json={"command": "refresh", "config_id": "private"})
    state = await client.get("/state?config_id=private&refresh=true&refresh_request_id=one")
    assert reads == []
    assert command.status_code == state.status_code == 503
    assert "private" not in state.text
    assert (await client.get("/health")).status_code == 200
    monkeypatch.setenv(variable, core_headers[header])
    assert (await client.get("/entities", headers=core_headers)).status_code == 503


@pytest.mark.anyio
async def test_background_refresh_checks_owner_after_lock(account, monkeypatch):
    _, reads = account
    lock = runtime.refresh_locks.setdefault("private", asyncio.Lock())
    async with lock:
        attempt = asyncio.create_task(runtime._read_and_store("private"))
        await asyncio.sleep(0)
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "replacement")
    with pytest.raises(HTTPException) as error:
        await attempt
    assert error.value.status_code == 503
    assert reads == []


@pytest.mark.anyio
async def test_queued_provider_request_checks_scope_before_send(account, monkeypatch):
    client = runtime.steam_client
    send = AsyncMock()
    transport = httpx.MockTransport(send)
    async with httpx.AsyncClient(transport=transport) as http:
        monkeypatch.setattr(client, "_http_client", http)
        gate = asyncio.Semaphore(0)
        monkeypatch.setattr(client, "_request_limit", gate)
        credentials = runtime._credentials_from_entry(runtime.registry.get("private"))
        attempt = asyncio.create_task(client._get("/synthetic", credentials))
        await asyncio.sleep(0)
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "replacement")
        gate.release()
        with pytest.raises(HTTPException) as error:
            await attempt
        assert error.value.status_code == 503
        send.assert_not_called()


@pytest.mark.anyio
async def test_new_identity_accepted_after_teardown(monkeypatch, core_headers):
    monkeypatch.setattr(lifespan, "startup_sync", AsyncMock())
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=core_headers
    ) as client:
        async with app.router.lifespan_context(app):
            monkeypatch.setenv("PIPHI_CONTAINER_ID", "replacement")
            client.headers["X-Container-Id"] = "replacement"
            assert (await client.get("/entities")).status_code == 503
        async with app.router.lifespan_context(app):
            response = await client.get("/entities")
            assert response.status_code == 200 and response.json()["entities"] == []
