from __future__ import annotations

import asyncio

import httpx
import pytest
from piphi_runtime_testkit_python import MockCoreServer, assert_entities_response, build_config_payload, build_runtime_headers

from piphi_network_nut.main import app
from piphi_network_nut.persistence import StateStore
from piphi_network_nut.protocol import NUTServerSnapshot
from piphi_network_nut.state import nut_service, registry, remove_config, starter, telemetry


class SequencedClient:
    def __init__(self) -> None: self.index = 0
    async def read(self):
        status = "OL" if self.index == 0 else "OB LB"
        self.index += 1
        return NUTServerSnapshot({"ups1": "Primary UPS"}, {"ups1": {"ups.status": status, "battery.charge": "75", "battery.runtime": "420", "ups.load": "35", "input.voltage": "121", "output.voltage": "120"}}, True)
    async def close(self): pass


async def wait_for(condition, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if condition(): return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out waiting for Runtime TestKit delivery")


@pytest.mark.asyncio
async def test_testkit_multi_layer_runtime_contract(monkeypatch, tmp_path) -> None:
    mock_core = MockCoreServer()
    old_telemetry, old_events, old_factory, old_store = telemetry.core_base_url, starter.event_client.core_base_url, nut_service.client_factory, nut_service.store
    telemetry.core_base_url = mock_core.base_url
    starter.event_client.core_base_url = mock_core.base_url
    nut_service.client_factory = lambda _config: SequencedClient()
    nut_service.store = StateStore(str(tmp_path / "private" / "state.json"))
    payload = build_config_payload(config_id="testkit-nut", device_id="testkit-nut", container_id="nut-container", integration_id="piphi-network-nut", extra={"host": "upsd.lan", "tls_policy": "required"})
    headers = build_runtime_headers(container_id="nut-container", internal_token="nut-token")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/config", json=payload, headers=headers)
            assert response.status_code == 200, response.text
            await wait_for(lambda: bool(mock_core.telemetry_requests))
            entities = assert_entities_response((await client.get("/entities", headers=headers)).json())["entities"]
            assert len(entities) == 1 and entities[0]["available_commands"] == []
            delivery = mock_core.telemetry_requests[-1]
            assert delivery.json_body["metrics"]["battery_charge_percent"] == 75
            await nut_service.refresh("testkit-nut")
            await wait_for(lambda: bool(mock_core.event_requests))
            event = mock_core.assert_event_sent(config_id="testkit-nut", device_id=entities[0]["device_id"], event_type="ups.on_battery")
            assert event.json_body["data"]["ups_name"] == "ups1"
    finally:
        if registry.get("testkit-nut") is not None: await remove_config("testkit-nut")
        telemetry.core_base_url, starter.event_client.core_base_url = old_telemetry, old_events
        nut_service.client_factory, nut_service.store = old_factory, old_store
        mock_core.shutdown()
