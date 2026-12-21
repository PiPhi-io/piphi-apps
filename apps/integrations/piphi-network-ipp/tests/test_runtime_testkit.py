from __future__ import annotations

import asyncio
from dataclasses import replace

import httpx
import pytest
from piphi_runtime_kit_python import build_local_event_record, schedule_event_delivery
from piphi_runtime_testkit_python import MockCoreServer, assert_entities_response, build_config_payload, build_runtime_headers

from piphi_network_ipp import state
from piphi_network_ipp.main import app

from .helpers import FakeClient, ipp_fixture

ORIGINAL_SCHEDULE_TELEMETRY = state._schedule_telemetry


async def wait_for(condition, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out waiting for Runtime TestKit delivery")


@pytest.mark.anyio
async def test_testkit_config_entities_telemetry_event_and_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state.runtime.auth, "container_id", "ipp-container")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "runtime-token")
    core = MockCoreServer()
    old_telemetry_url = state.telemetry.core_base_url
    old_event_url = state.events.core_base_url
    state.telemetry.core_base_url = core.base_url
    state.events.core_base_url = core.base_url
    initial = ipp_fixture("full.json")
    fake = FakeClient([initial, replace(initial, state="printing")])
    monkeypatch.setattr(state, "client_factory", lambda _config: fake)
    monkeypatch.setattr(state, "_schedule_telemetry", ORIGINAL_SCHEDULE_TELEMETRY)

    def deliver_event(event_type, device, payload=None):
        event = build_local_event_record(event_type=event_type, device=device, payload=payload or {}, source="piphi-network-ipp", severity="info")
        state.registry.append_event(event)
        state._track_task(schedule_event_delivery(process_state=state.runtime.process_state, event_client=state.events, auth_context=state.runtime.auth, event_type=event_type, device=device, payload=payload or {}, source="piphi-network-ipp", severity="info"))
        return event

    monkeypatch.setattr(state, "append_runtime_event", deliver_event)
    payload = build_config_payload(
        config_id="ipp-test", device_id="core-proposed-id", container_id="ipp-container",
        integration_id="piphi-network-ipp",
        extra={"uri": "ipp://printer.local:631/ipp/print", "poll_interval_seconds": 3600},
    )
    headers = build_runtime_headers(container_id="ipp-container", internal_token="runtime-token")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime") as client:
            configured = await client.post("/config", json=payload, headers=headers)
            assert configured.status_code == 200, configured.text
            await wait_for(lambda: bool(core.telemetry_requests and core.event_requests))
            entity = assert_entities_response((await client.get("/entities", headers=headers)).json())["entities"][0]
            assert entity["device_id"] == "ipp-cfe92100-67c4-11d4-a45f-f8d027761251"
            telemetry = core.assert_telemetry_sent(config_id="ipp-test", device_id=entity["device_id"])
            assert telemetry.json_body["metrics"]["pages_completed"] == 1234
            core.assert_event_sent(config_id="ipp-test", event_type="runtime.config.applied")
            refreshed = await client.post("/command", headers=headers, json={"contract_version": "automation.runtime.command.v1", "command": "refresh", "config_id": "ipp-test", "device_id": entity["device_id"], "params": {}, "capability": "device.refresh"})
            assert refreshed.status_code == 200, refreshed.text
    finally:
        await asyncio.sleep(0.05)
        state.telemetry.core_base_url = old_telemetry_url
        state.events.core_base_url = old_event_url
        core.shutdown()
