from __future__ import annotations

import asyncio

import httpx
import pytest
from conftest import FakeClient, load_device
from piphi_runtime_kit_python import schedule_event_delivery, schedule_telemetry_delivery
from piphi_runtime_testkit_python import (
    MockCoreServer,
    assert_entities_response,
    build_config_payload,
    build_runtime_headers,
)

from piphi_network_wled import state
from piphi_network_wled.main import app


async def wait_for(condition, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if condition():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out waiting for Runtime TestKit delivery")


@pytest.mark.anyio
async def test_testkit_config_entities_telemetry_event_and_command(monkeypatch, tmp_path) -> None:
    core = MockCoreServer()
    old_telemetry = state.telemetry.core_base_url
    old_events = state.events.core_base_url
    FakeClient.devices = {"192.168.1.30": load_device()}
    FakeClient.errors = {}
    monkeypatch.setattr(state, "client_factory", FakeClient)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", schedule_telemetry_delivery)
    monkeypatch.setattr(state, "schedule_event_delivery", schedule_event_delivery)
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "wled-container")
    monkeypatch.setenv("PIPHI_STATE_SNAPSHOT_PATH", str(tmp_path / "state.json"))
    state.telemetry.core_base_url = core.base_url
    state.events.core_base_url = core.base_url
    headers = build_runtime_headers(container_id="wled-container", internal_token="runtime-token")
    payload = build_config_payload(
        config_id="testkit-wled",
        device_id="core-proposed",
        container_id="wled-container",
        integration_id="00000000-0000-4000-8000-000000000001",
        extra={"host": "192.168.1.30", "poll_interval_seconds": 900},
    )
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://runtime"
        ) as client:
            response = await client.post("/config", json=payload, headers=headers)
            assert response.status_code == 200, response.text
            await wait_for(lambda: bool(core.telemetry_requests and core.event_requests))
            entities = assert_entities_response((await client.get("/entities", headers=headers)).json())[
                "entities"
            ]
            segment = next(item for item in entities if item["id"].endswith("segment-0"))
            core.assert_telemetry_sent(config_id="testkit-wled", device_id="wled-aabbccddeeff")
            core.assert_event_sent(config_id="testkit-wled", event_type="runtime.config.applied")
            diagnostics = await client.get("/diagnostics", headers=headers)
            assert diagnostics.status_code == 200
            assert diagnostics.json()["diagnostics"]["storage_ready"] is True
            assert (await client.get("/state", headers=headers)).status_code == 200
            assert (await client.get("/events", headers=headers)).status_code == 200
            example = await client.post("/telemetry/device/testkit-wled/example", headers=headers, json={})
            assert example.status_code == 410
            assert example.json()["ok"] is False
            command = await client.post(
                "/command",
                headers=headers,
                json={
                    "contract_version": "automation.runtime.command.v1",
                    "command": "set_power",
                    "config_id": "testkit-wled",
                    "device_id": "wled-aabbccddeeff",
                    "entity_id": segment["id"],
                    "params": {"on": False},
                    "capability": "action.set_power",
                },
            )
            assert command.status_code == 200, command.text
            assert command.json()["status"] == "success"
            removed = await client.post("/deconfigure/testkit-wled", headers=headers)
            assert removed.status_code == 200
            assert state.registry.get("testkit-wled") is None
    finally:
        if state.registry.get("testkit-wled") is not None:
            await state.remove_config("testkit-wled")
        state.telemetry.core_base_url = old_telemetry
        state.events.core_base_url = old_events
        core.shutdown()


@pytest.mark.anyio
async def test_runtime_auth_fails_closed(monkeypatch) -> None:
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://runtime") as client:
        assert (await client.get("/health")).status_code == 200
        assert (await client.get("/entities")).status_code == 503
        assert (await client.get("/diagnostics")).status_code == 503
