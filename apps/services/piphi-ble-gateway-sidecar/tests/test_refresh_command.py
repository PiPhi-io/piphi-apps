from unittest.mock import AsyncMock

import httpx
import pytest
from piphi_runtime_kit_python import SQLiteAutomationIdempotencyStore

from piphi_ble_gateway_sidecar import state
from piphi_ble_gateway_sidecar.main import app
from piphi_ble_gateway_sidecar.schemas import DeviceConfig


@pytest.mark.anyio
async def test_refresh_replaces_snapshot_only_after_fresh_diagnostics(monkeypatch):
    diagnostics = AsyncMock(side_effect=[
        {"last_observation_age_ms": 5},
        {"last_observation_age_ms": 42, "consumers": {"a": {"drops": 3}}},
        OSError("private adapter error"),
    ])
    monkeypatch.setattr(state.gateway, "diagnostics", diagnostics)
    await state.apply_config(DeviceConfig(id="gateway", alias="Lab"))
    payload = {"command": "refresh", "config_id": "gateway"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime",
        headers={"X-PiPhi-Integration-Token": "test-token", "X-Container-Id": "test-container"},
    ) as client:
        reply = await client.post("/command", json=payload)
        snapshot = state.registry.state_snapshots["gateway"]
        assert snapshot["state"]["last_observation_age_ms"] == 42
        assert snapshot["state"]["drops"] == 3
        assert snapshot["state"]["alias"] == "Lab"
        assert reply.json()["ok"] is True
        failed = await client.post("/command", json=payload)
        assert failed.status_code == 422 and failed.json()["ok"] is False
        assert "private adapter" not in failed.text
        assert state.registry.state_snapshots["gateway"] == snapshot


@pytest.mark.anyio
@pytest.mark.parametrize("failure", ["config_id", "device_id", "wrong", "replay", "put"])
async def test_keyed_gateway_refresh_binding_and_delivery(monkeypatch, tmp_path, failure):
    store = SQLiteAutomationIdempotencyStore(tmp_path / "commands.sqlite")
    monkeypatch.setattr(state.automations, "idempotency_store", store)
    diagnostics = AsyncMock(return_value={})
    monkeypatch.setattr(state.gateway, "diagnostics", diagnostics)
    await state.apply_config(DeviceConfig(id="gateway", device_id="receiver"))
    diagnostics.reset_mock()
    payload = {"command": "refresh", "config_id": "gateway", "device_id": "receiver"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime",
        headers={"X-PiPhi-Integration-Token": "test-token", "X-Container-Id": "test-container",
                 "X-PiPhi-Idempotency-Key": "key"},
    ) as client:
        if failure in ("config_id", "device_id", "wrong"):
            bad = {"device_id": "wrong"} if failure == "wrong" else {"target": {failure: "wrong"}}
            assert (await client.post("/command", json={**payload, **bad})).status_code == 400
            assert await store.get("refresh:key") is None
            diagnostics.assert_not_awaited()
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
            assert sent["device_id"] == "receiver" and sent["ok"]
            assert (await client.post("/command", json=payload)).json()["replayed"]
            state.registry.get("gateway")["device_id"] = "replacement"
            rejected = await client.post("/command", json=payload)
            assert not rejected.json()["ok"] and "receiver" not in rejected.text
        diagnostics.assert_awaited_once()
