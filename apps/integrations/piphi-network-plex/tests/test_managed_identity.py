import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from plex_simulator import SimulatedPlexClient

from piphi_network_plex import lifecycle, state
from piphi_network_plex.app import create_app
from piphi_network_plex.routes import config

HEADERS = {"X-Container-Id": "owner", "X-PiPhi-Integration-Token": "secret"}
INSTALLED = "23456789-1234-4234-8234-123456789abc"
OTHER = "23456789-1234-4234-8234-123456789abd"


@pytest.mark.anyio
async def test_installed_sync_replay_and_restore(monkeypatch, runtime_headers):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    monkeypatch.setattr(state.plex_service, "client", SimulatedPlexClient())
    monkeypatch.setattr("piphi_network_plex.service.schedule_telemetry_delivery", lambda **kw: None)
    monkeypatch.setattr("piphi_network_plex.service.schedule_event_delivery", lambda **kw: None)
    fetch = AsyncMock(return_value=httpx.Response(200, json=[]))
    monkeypatch.setattr(httpx.AsyncClient, "get", fetch)
    scope = {"container_id": "plex-container", "integration_id": INSTALLED}
    item = {**scope, "id": "one", "config_id": "one", "configId": "one", "containerId": "plex-container",
            "integrationId": INSTALLED, "token": "fixture"}
    snapshot = {**scope, "schema_version": 1, "generation": 7, "reason": "update",
                "configs": [item], "deleted_config_ids": [], "config_hash": "sha256:fixture"}
    app = create_app()
    async with lifecycle.lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=runtime_headers
    ) as client:
        for _ in range(2):
            response = await client.post("/config/sync", json=snapshot)
            assert response.status_code == 200, response.text
            assert response.json()["active_config_ids"] == ["one"]
            assert state.registry.get("one")["integration_id"] == INSTALLED
        for bad in ({"integrationId": OTHER}, {"integration_id": state.INTEGRATION_ID},
                    {"containerId": "wrong"}, {"configId": "other"}, {"internal_token": "invalid"}):
            invalid = {**snapshot, "generation": 8, "configs": [{**item, **bad}]}
            assert (await client.post("/config/sync", json=invalid)).status_code in (401, 422)
        assert state.config_sync.get_current_generation() == 7
        duplicate = f'{{"integration_id":"{INSTALLED}","integration_id":"{INSTALLED}"}}'
        assert (await client.post("/config", content=duplicate)).status_code == 401
        assert (await client.post("/config", json={**item, "alias": "updated"})).status_code == 200
        assert state.registry.get("one")["alias"] == "updated"
        assert state.registry.get("one")["integration_id"] == INSTALLED
        monkeypatch.setenv("PIPHI_INTEGRATION_ID", OTHER)
        assert (await client.post("/config", json=item)).status_code == 503
        monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
        assert (await client.post("/deconfigure", json={"config": item, "id": "other"})).status_code == 422
        assert state.registry.ids() == ["one"]
        assert (await client.post("/deconfigure", json={"config_id": "one", "config": item})).status_code == 200
        assert not state.registry.ids()
    fetch.return_value = httpx.Response(200, json=[{**scope, "config_id": "one", "config_data": {"token": "fixture"}}])
    async with lifecycle.lifespan(app):
        assert state.registry.get("one")["integration_id"] == INSTALLED
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", OTHER)
    async with lifecycle.lifespan(app):
        assert not state.registry.ids()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test", headers=runtime_headers
        ) as client:
            assert (await client.post("/config/sync", json=snapshot)).status_code == 401
            replacement = {**item, "integration_id": OTHER, "integrationId": OTHER}
            assert (await client.post("/config", json=replacement)).status_code == 200
            assert state.registry.get("one")["integration_id"] == OTHER


@pytest.mark.anyio
async def test_scope_precedes_config_and_provider_access(monkeypatch):
    monkeypatch.setenv("PIPHI_ENV", "development")
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    apply = AsyncMock()
    monkeypatch.setattr(config, "apply_config", apply)
    sync = AsyncMock(return_value={"status": "synced"})
    monkeypatch.setattr(config, "apply_runtime_config_snapshot", sync)
    before = (state.runtime.auth.container_id, state.runtime.auth.internal_token)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/provider/instances")).status_code == 503
        monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "secret")
        assert (await client.get("/entities", headers=HEADERS)).status_code == 503
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
        for key, value in HEADERS.items():
            for headers in (
                {key: value}, {**HEADERS, key: "wrong"}, {**HEADERS, key: value + ",other"},
                [*HEADERS.items(), (key, value)],
            ):
                assert (await client.get("/provider/instances", headers=headers)).status_code == 401
        assert (await client.get("/entities?containerId=other", headers=HEADERS)).status_code == 401
        assert (await client.get("/entities?containerId=owner&container_id=owner", headers=HEADERS)).status_code == 401
        for body in (
            '{"container_id":"other"}', '{"containerId":"owner","container_id":"owner"}',
            '{"container_id":"other","container_id":"owner"}',
            '{"container_id":"owner","container_id":"owner"}',
            '{"configs":[{"metadata":{"containerId":"other"}}]}', '{"internalToken":"other"}',
        ):
            response = await client.post("/config/sync", headers=HEADERS, content=body)
            assert response.status_code == 401
        payload = {"id": "one", "token": "plex-device-token"}
        foreign = {**payload, "integration_id": INSTALLED}
        assert (await client.post("/config", headers=HEADERS, json=foreign)).status_code == 401
        payload["integration_id"] = state.INTEGRATION_ID
        response = await client.post("/config", headers=HEADERS, json={**payload, "container_id": "other"})
        assert response.status_code == 401
        apply.assert_not_awaited()
        sync.assert_not_awaited()
        assert (state.runtime.auth.container_id, state.runtime.auth.internal_token) == before
        assert (await client.post("/config", headers=HEADERS, json=payload)).status_code == 200
        assert apply.await_args.args[0].container_id == "owner"
        assert apply.await_args.args[0].token.get_secret_value() == "plex-device-token"
        snapshot = {"containerId": "owner", "configs": [payload]}
        assert (await client.post("/config/sync", headers=HEADERS, json=snapshot)).status_code == 200
        assert sync.await_args.args[0].configs[0].container_id == "owner"
        assert (state.runtime.auth.container_id, state.runtime.auth.internal_token) == before
        assert (await client.post("/telemetry/example", headers=HEADERS)).status_code == 410


@pytest.mark.anyio
async def test_no_startup_fetch_without_identity(monkeypatch):
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "secret")
    client = AsyncMock()
    apply = AsyncMock()
    monkeypatch.setattr(lifecycle, "apply_runtime_config_snapshot", apply)
    await lifecycle.startup_sync(state.runtime, client)
    client.get.assert_not_awaited()
    apply.assert_not_awaited()
    app = create_app()
    async with lifecycle.lifespan(app):
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
            assert (await http.get("/entities", headers=HEADERS)).status_code == 503


@pytest.mark.anyio
async def test_repeated_lifespans_forget_owner(monkeypatch):
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, json=[])))
    app = create_app()
    async with lifecycle.lifespan(app):
        state.registry.set("old", {"device_id": "private"})
        state.registry.update_state("old", {"private": True}, device_id="private")
        state.registry.append_event({"owner": "old"})
        state.config_sync.mark_generation(42)
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "next")
    async with lifecycle.lifespan(app):
        assert not state.registry.entries
        assert not state.registry.state_snapshots
        assert not state.registry.recent_events
        assert state.config_sync.get_current_generation() is None
        assert state.runtime.auth.container_id == "next"
    assert not state.runtime.auth.internal_token
    assert not app.state.identity[0]


@pytest.mark.anyio
async def test_cancel_partial_startup_stops_first_poller(monkeypatch):
    rows = [{"config_id": key, "config_data": {"id": key, "token": key}} for key in ("first", "second")]
    monkeypatch.setattr(httpx.AsyncClient, "get", AsyncMock(return_value=httpx.Response(200, json=rows)))
    monkeypatch.setattr("piphi_network_plex.service.schedule_telemetry_delivery", lambda **kw: None)
    monkeypatch.setattr("piphi_network_plex.service.schedule_event_delivery", lambda **kw: None)
    peer = SimulatedPlexClient()
    discover = peer.discover
    ready = asyncio.Event()

    async def block_second(token, **kwargs):
        if token == "second":
            ready.set()
            await asyncio.Event().wait()
        return await discover(token, **kwargs)

    monkeypatch.setattr(peer, "discover", block_second)
    monkeypatch.setattr(state.plex_service, "client", peer)
    context = lifecycle.lifespan(create_app())
    startup = asyncio.create_task(context.__aenter__())
    try:
        await asyncio.wait_for(ready.wait(), 2)
        poll = state.plex_service.connections["first"].task
        assert poll and not poll.done()
    finally:
        startup.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(startup, 2)
    assert poll.done()
    assert not state.plex_service.connections
    assert not state.registry.entries
    assert not state.runtime.auth.internal_token
