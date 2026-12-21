import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from piphi_runtime_kit_python import SQLiteAutomationIdempotencyStore

from piphi_network_bermuda_presence import state
from piphi_network_bermuda_presence.coordinator import PresenceCoordinator
from piphi_network_bermuda_presence.main import app
from piphi_network_bermuda_presence.schemas import DeviceConfig


@pytest.mark.anyio
async def test_refresh_requires_coordinator_but_accepts_coalescing(monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    config = DeviceConfig(
        id="bounded", gateway_url="https://gateway.test", api_token="test-consumer-capability",
        consumer_id="bounded", selected_device_handles=["ble_" + "1" * 32],
    )
    coordinator = PresenceCoordinator(config, lambda *_: None)
    release = asyncio.Event()
    refresh = AsyncMock(side_effect=release.wait)
    monkeypatch.setattr(coordinator, "refresh_once", refresh)
    monkeypatch.setattr(state, "coordinators", {})
    payload = {"command": "refresh", "config_id": config.id}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime",
        headers={"X-PiPhi-Integration-Token": "test-token", "X-Container-Id": "bermuda-test"},
    ) as client:
        missing = await client.post("/command", json=payload)
        assert missing.status_code == 422
        assert missing.json()["ok"] is False and missing.json()["retryable"] is False
        state.coordinators[config.id] = coordinator
        monkeypatch.setitem(state.registry.entries, config.id, state.make_entry(config))
        try:
            for queued in (True, False):
                result = (await client.post("/command", json=payload)).json()
                assert result["ok"] is True and result["refresh_queued"] is queued
                assert result["refresh_coalesced"] is not queued
        finally:
            release.set()
            if coordinator._refresh_task:
                await coordinator._refresh_task
        refresh.assert_awaited_once()


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["config_id", "device_id", "wrong", "replay", "put"])
async def test_keyed_presence_refresh_binding_and_delivery(monkeypatch, tmp_path, failure):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "test-token")
    store = SQLiteAutomationIdempotencyStore(tmp_path / "commands.sqlite")
    monkeypatch.setattr(state.automations, "idempotency_store", store)
    coordinator = Mock()
    coordinator.request_refresh.return_value = True
    monkeypatch.setitem(state.coordinators, "bounded", coordinator)
    entry = {"config_id": "bounded", "device_id": "consumer"}
    monkeypatch.setitem(state.registry.entries, "bounded", entry)
    payload = {"command": "refresh", **entry}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime",
        headers={"X-PiPhi-Integration-Token": "test-token", "X-Container-Id": "bermuda-test",
                 "X-PiPhi-Idempotency-Key": "key"},
    ) as client:
        if failure in ("config_id", "device_id", "wrong"):
            bad = {"device_id": "wrong"} if failure == "wrong" else {"target": {failure: "wrong"}}
            assert (await client.post("/command", json={**payload, **bad})).status_code == 400
            assert await store.get("refresh:key") is None
            coordinator.request_refresh.assert_not_called()
            return
        if failure == "put":
            monkeypatch.setattr(store, "put", AsyncMock(side_effect=OSError("private ledger")))
            for _ in range(2):
                reply = await client.post("/command", json=payload)
                assert reply.status_code == 200 and reply.json()["delivery_status"] == "ambiguous"
                assert not reply.json()["retryable"] and not reply.json()["ok"]
                assert "private ledger" not in reply.text
        else:
            del payload["device_id"]
            sent = (await client.post("/command", json=payload)).json()
            assert sent["device_id"] == "consumer" and sent["ok"]
            assert (await client.post("/command", json=payload)).json()["replayed"]
            entry["device_id"] = "replacement"
            rejected = await client.post("/command", json=payload)
            assert not rejected.json()["ok"] and "consumer" not in rejected.text
        coordinator.request_refresh.assert_called_once()
