from __future__ import annotations

import httpx
import pytest

from piphi_network_nut.main import app

HEADERS = {"x-container-id": "nut-container", "x-piphi-integration-token": "nut-token"}


@pytest.fixture(autouse=True)
def managed_runtime(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "nut-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "nut-token")


@pytest.mark.anyio
async def test_runtime_auth_and_fail_closed_command_route() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/diagnostics")).status_code == 401
        assert (await client.get("/ui-config", headers=HEADERS)).status_code == 200
        denied = await client.post("/command", headers=HEADERS, json={"command": "INSTCMD", "params": {"name": "load.off"}})
        assert denied.status_code == 405
        assert "read-only" in denied.json()["detail"]
        assert (await client.post("/telemetry/example", headers=HEADERS)).status_code == 404
        assert (await client.post("/events/example", headers=HEADERS)).status_code == 404


@pytest.mark.anyio
@pytest.mark.parametrize(
    "payload",
    [
        {"command": "SET", "params": {"variable": "battery.charge", "value": "0"}},
        {"command": "INSTCMD", "params": {"name": "load.off"}},
        {"command": "FSD"},
        {"command": "LOGIN", "params": {"ups": "ups1"}},
        {"command": "shutdown.return"},
        {"command": "outlet.1.load.off"},
        {"command": "arbitrary", "params": {"raw": "VER"}},
    ],
)
async def test_every_mutating_command_shape_is_rejected(payload) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.post("/command", headers=HEADERS, json=payload)
    assert denied.status_code == 405
    assert denied.json() == {"detail": "This integration is strictly read-only; commands are not supported"}


@pytest.mark.anyio
async def test_runtime_auth_complete_wrong_and_incomplete_matrix() -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/contract", headers=HEADERS)).status_code == 200
        for name in HEADERS:
            assert (await client.get("/contract", headers={name: HEADERS[name]})).status_code == 401
            assert (await client.get("/contract", headers={**HEADERS, name: "wrong"})).status_code == 401
