from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from piphi_network_reolink import lifecycle, state
from piphi_network_reolink.app import create_app
from piphi_network_reolink.routes import config
from piphi_network_reolink.schemas import DeviceConfig

HEADERS = {"X-Container-Id": "owner", "X-PiPhi-Integration-Token": "secret"}
INSTALLED = "23456789-1234-4234-8234-123456789abc"
OTHER = "23456789-1234-4234-8234-123456789abd"


@pytest.mark.anyio
async def test_installed_sync_replay_and_restore(monkeypatch, runtime_headers):
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    camera = AsyncMock()
    camera.refresh.return_value = {"hardware_id": "fixture", "channels": []}
    monkeypatch.setattr(state.runtime_data, "client_connector", AsyncMock(return_value=camera))
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: None)
    scope = {"container_id": "camera-container", "integration_id": INSTALLED}
    item = {**scope, "id": "one", "config_id": "one", "configId": "one", "containerId": "camera-container",
            "integrationId": INSTALLED, "host": "192.0.2.1", "username": "fixture", "password": "fixture"}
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
    async with lifecycle.lifespan(app):
        assert not state.registry.ids()
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", INSTALLED)
    async with lifecycle.lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=runtime_headers
    ) as client:
        assert state.registry.get("one")["integration_id"] == INSTALLED
        assert (await client.post("/deconfigure", json={"config": item, "id": "other"})).status_code == 422
        assert state.registry.ids() == ["one"]
        assert (await client.post("/deconfigure", json={"config_id": "one", "config": item})).status_code == 200
        assert not state.registry.ids()
    monkeypatch.setenv("PIPHI_INTEGRATION_ID", OTHER)
    async with lifecycle.lifespan(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=runtime_headers
    ) as client:
        assert (await client.post("/config/sync", json=snapshot)).status_code == 401
        replacement = {**item, "integration_id": OTHER, "integrationId": OTHER}
        assert (await client.post("/config", json=replacement)).status_code == 200
        assert state.registry.get("one")["integration_id"] == OTHER


@pytest.mark.anyio
async def test_scope_precedes_camera_and_inventory_access(monkeypatch):
    monkeypatch.setenv("PIPHI_ENV", "development")
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "true")
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    apply = AsyncMock()
    monkeypatch.setattr(config, "apply_config", apply)
    sync = AsyncMock(return_value={"status": "synced"})
    monkeypatch.setattr(config, "config_sync", Mock(apply_snapshot=sync))
    store = Mock()
    monkeypatch.setattr(state.runtime_data, "inventory_store", store)
    before = (state.runtime.auth.container_id, state.runtime.auth.internal_token)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/entities")).status_code == 503
        monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "secret")
        assert (await client.get("/entities", headers=HEADERS)).status_code == 503
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
        for key, value in HEADERS.items():
            for headers in (
                {key: value}, {**HEADERS, key: "wrong"}, {**HEADERS, key: value + ",other"},
                [*HEADERS.items(), (key, value)],
            ):
                assert (await client.get("/entities", headers=headers)).status_code == 401
        assert (await client.get("/entities?container_id=other", headers=HEADERS)).status_code == 401
        assert (await client.get("/entities?containerId=owner&container_id=owner", headers=HEADERS)).status_code == 401
        for body in (
            '{"container_id":"other"}', '{"containerId":"owner","container_id":"owner"}',
            '{"container_id":"other","container_id":"owner"}',
            '{"container_id":"owner","container_id":"owner"}',
            '{"configs":[{"metadata":{"containerId":"other"}}]}', '{"internalToken":"other"}',
        ):
            response = await client.post("/config/sync", headers=HEADERS, content=body)
            assert response.status_code == 401
        payload = {"id": "one", "host": "192.0.2.1", "username": "user", "password": "private"}
        foreign = {**payload, "integration_id": INSTALLED}
        assert (await client.post("/config", headers=HEADERS, json=foreign)).status_code == 401
        payload["integration_id"] = state.INTEGRATION_ID
        response = await client.post("/config", headers=HEADERS, json={**payload, "container_id": "other"})
        assert response.status_code == 401
        apply.assert_not_awaited()
        sync.assert_not_awaited()
        assert not store.mock_calls
        assert (state.runtime.auth.container_id, state.runtime.auth.internal_token) == before
        assert (await client.post("/config", headers=HEADERS, json=payload)).status_code == 200
        assert apply.await_args.args[0].container_id == "owner"
        snapshot = {"containerId": "owner", "configs": [payload]}
        assert (await client.post("/config/sync", headers=HEADERS, json=snapshot)).status_code == 200
        assert sync.await_args.kwargs["snapshot"].configs[0].container_id == "owner"
        assert (state.runtime.auth.container_id, state.runtime.auth.internal_token) == before
        assert (await client.post("/telemetry/example", headers=HEADERS)).status_code == 410


@pytest.mark.anyio
async def test_restore_requires_managed_inventory(monkeypatch):
    monkeypatch.delenv("PIPHI_CONTAINER_ID", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "secret")
    store = state.runtime_data.inventory_store
    store.save({"foreign": {"container_id": "other", "device_id": "d", "hardware_id": "h"}})
    try:
        app = create_app()
        async with lifecycle.lifespan(app):
            assert state.registry.get("foreign") is None
        await lifecycle.startup_sync(state.runtime, None)
        assert state.registry.get("foreign") is None
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner")
        await lifecycle.startup_sync(state.runtime, None)
        assert state.registry.get("foreign") is None
        store.path.write_text(
            '{"schema_version":1,"entries":{"foreign":{"device_id":"d","hardware_id":"h",'
            '"container_id":"other","container_id":"owner"}}}', encoding="utf-8"
        )
        await lifecycle.startup_sync(state.runtime, None)
        assert state.registry.get("foreign") is None
    finally:
        state.registry.remove("foreign")


def test_inventory_rejects_conflicting_config_alias():
    store = state.runtime_data.inventory_store
    entry = {"container_id": "camera-container", "device_id": "d", "hardware_id": "h", "config_id": "home"}
    store.save({"home": {**entry, "configId": "other"}})
    assert store.load() == {}
    store.save({"home": {**entry, "configId": "home"}})
    assert "home" in store.load()


@pytest.mark.anyio
async def test_repeated_lifespans_forget_owner(monkeypatch):
    app = create_app()
    data = state.runtime_data
    camera = AsyncMock()
    async with lifecycle.lifespan(app):
        data.configs["old"] = DeviceConfig(id="old", host="192.0.2.1", username="user", password="private")
        data.clients["old"] = camera
        state.registry.set("old", {"device_id": "private"})
        state.registry.update_state("old", {"private": True}, device_id="private")
        state.registry.append_event({"owner": "old"})
        state.config_sync.mark_generation(42)
        await state._subscribe_client("old", camera)
        callback = camera.subscribe.await_args.args[0]
    camera.close.assert_awaited_once()
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "next")
    async with lifecycle.lifespan(app):
        await callback()
        assert not data.configs
        assert not data.clients
        assert not data.subscriptions
        assert not data.push_sequence
        assert data.push_queue.queue.empty()
        assert not state.registry.entries
        assert not state.registry.state_snapshots
        assert not state.registry.recent_events
        assert state.config_sync.get_current_generation() is None
        assert state.runtime.auth.container_id == "next"
    assert not state.runtime.auth.internal_token
    assert not app.state.identity[0]
