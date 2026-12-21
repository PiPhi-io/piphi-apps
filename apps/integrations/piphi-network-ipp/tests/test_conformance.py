from __future__ import annotations
from dataclasses import replace

import httpx
import pytest

from piphi_network_ipp import state
from piphi_network_ipp.main import app
from piphi_network_ipp.schemas import DeviceConfig

from .helpers import RUNTIME_HEADERS, FakeClient, ipp_fixture


@pytest.mark.anyio
async def test_config_entities_state_refresh_and_unload(monkeypatch: pytest.MonkeyPatch) -> None:
    initial = ipp_fixture("full.json")
    fake = FakeClient([initial, replace(initial, state="printing")])
    monkeypatch.setattr(state, "client_factory", lambda _config: fake)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime", headers=RUNTIME_HEADERS) as client:
        configured = await client.post("/config", json={"id": "printer-one", "uri": "ipp://printer.local:631/ipp/print"})
        assert configured.status_code == 200, configured.text
        entities = (await client.get("/entities")).json()["entities"]
        assert entities[0]["device_id"] == "ipp-cfe92100-67c4-11d4-a45f-f8d027761251"
        assert "markers" in entities[0]["capabilities"]
        refreshed = await client.post("/command", json={"contract_version": "automation.runtime.command.v1", "command": "refresh", "config_id": "printer-one", "device_id": entities[0]["device_id"], "params": {}, "capability": "device.refresh"})
        assert refreshed.status_code == 200, refreshed.text
        body = (await client.get("/state")).json()
        assert "printing" in str(body)
        removed = await client.post("/deconfigure/printer-one")
        assert removed.status_code == 200
        assert fake.closed


@pytest.mark.anyio
async def test_auth_fails_closed_except_health(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIPHI_ALLOW_UNAUTHENTICATED", raising=False)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "expected")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/entities")).status_code == 401
        headers = {**RUNTIME_HEADERS, "X-PiPhi-Integration-Token": "expected"}
        assert (await client.get("/entities", headers=headers)).status_code == 200
