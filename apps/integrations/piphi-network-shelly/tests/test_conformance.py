from __future__ import annotations

from uuid import uuid4

import httpx
import pytest
from piphi_runtime_testkit_python import (
    assert_entities_response,
    build_config_payload,
    build_runtime_headers,
)

from piphi_network_shelly.main import app


@pytest.mark.anyio
async def test_runtime_testkit_config_entities_state_and_command(fake_clients) -> None:
    payload = build_config_payload(
        config_id="shelly-test",
        device_id="ignored-host-identity",
        container_id="shelly-container",
        integration_id="piphi-network-shelly",
        extra={"host": "192.168.1.20", "allowed_switches": [0]},
    )
    headers = build_runtime_headers(
        container_id="shelly-container", internal_token="runtime-secret"
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post("/config", json=payload, headers=headers)
        assert response.status_code == 200

        entities_response = await client.get("/entities", headers=headers)
        entities = assert_entities_response(entities_response.json())["entities"]
        switch = next(item for item in entities if item["component"] == "switch:0")
        assert switch["id"] == "shelly-aabbccddeeff:switch:0"
        assert "set_switch" in switch["capabilities"]

        state_response = await client.get("/state", headers=headers)
        assert state_response.status_code == 200
        assert "password" not in state_response.text

        command = await client.post(
            "/command",
            headers=headers,
            json={
                "contract_version": "automation.runtime.command.v1",
                "command": "set_switch",
                "target": {"config_id": "shelly-test", "device_id": "shelly-aabbccddeeff"},
                "params": {"channel": 0, "on": False},
                "capability": "action.set_switch",
                "capability_requirements": ["action.set_switch"],
                "idempotency_key": f"switch-0-off-{uuid4()}",
            },
        )
        assert command.status_code == 200
        assert command.json()["error"] is None
        assert command.json()["status"] == "ok"
        assert fake_clients[0].writes == [(0, False)]


@pytest.mark.anyio
async def test_production_routes_fail_closed_without_runtime_auth(monkeypatch) -> None:
    monkeypatch.setenv("PIPHI_ENV", "production")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/entities")).status_code == 503
        assert (await client.get("/diagnostics")).status_code == 503


@pytest.mark.anyio
async def test_manual_discovery_diagnostics_events_and_negative_commands() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        discovered = await client.post(
            "/discover", json={"inputs": {"host": "192.168.1.50", "port": 80}}
        )
        assert discovered.status_code == 200
        assert "192.168.1.50" in discovered.text
        assert (await client.get("/ui-config")).status_code == 200
        assert (await client.get("/events")).status_code == 200
        assert (await client.get("/diagnostics")).status_code == 200
        assert (await client.post("/command", json={})).status_code == 400
        assert (
            await client.post("/command", json={"command": "Shelly.FactoryReset"})
        ).status_code == 400
