from __future__ import annotations

import httpx
import pytest

from piphi_ble_gateway_sidecar.contract import COMMANDS, REQUIRED_ENDPOINTS
from piphi_ble_gateway_sidecar.main import app


@pytest.mark.anyio
async def test_examples_are_gone_and_leave_events_unchanged():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
        headers={"x-container-id": "test-container", "x-piphi-integration-token": "test-token"},
    ) as client:
        before = await client.get("/events")
        assert before.status_code == 200
        for kind in ("events", "telemetry"):
            for path in (f"/{kind}/example", f"/{kind}/device/missing/example"):
                response = await client.post(path)
                assert response.status_code == 410
                assert response.json()["ok"] is False
        assert (await client.get("/events")).json() == before.json()


def test_runtime_implements_contract_routes() -> None:
    routes = set(app.openapi()["paths"])
    for path in [
        "/health",
        "/diagnostics",
        "/discover",
        "/config",
        "/config/sync",
        "/deconfigure",
        "/deconfigure/{config_id}",
        "/ui-config",
        "/entities",
        "/state",
        "/contract",
        "/events",
        "/events/device/{config_id}/example",
        "/telemetry/example",
        "/telemetry/device/{config_id}/example",
        "/command",
        "/v1/ble/consumers/{consumer_id}",
        "/v1/ble/observations/{consumer_id}",
        "/v1/ble/snapshot/{consumer_id}",
    ]:
        assert path in routes

    assert REQUIRED_ENDPOINTS == ["health", "entities", "command", "config", "ui_config"]
    assert "refresh" in COMMANDS
