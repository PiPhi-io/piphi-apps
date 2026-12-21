from __future__ import annotations

import httpx
import pytest

from piphi_network_pfsense import state
from piphi_network_pfsense.main import app
from piphi_network_pfsense.schemas import DeviceConfig
from piphi_network_pfsense.service import ActiveFirewall
from piphi_network_pfsense.state import pfsense_service, registry


@pytest.mark.anyio
@pytest.mark.parametrize("status", [False, None, True])
async def test_restart_reports_only_provider_acceptance(
    monkeypatch, runtime_headers, status
) -> None:
    calls = []
    events = []

    class Peer:
        async def restart_service(self, name):
            calls.append(name)
            return {"name": name, "status": status}

    config = DeviceConfig(
        id="restart-test",
        host="firewall.invalid",
        api_key="test-only",
        enable_service_restart=True,
        allowed_services=["telegraf"],
    )
    entry = state.make_entry(config)
    monkeypatch.setitem(
        pfsense_service._active, config.id, ActiveFirewall(config, entry, Peer())
    )
    monkeypatch.setattr(
        state, "append_runtime_event", lambda name, _, data: events.append((name, data))
    )
    registry.set(config.id, entry)
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers=runtime_headers,
        ) as client:
            response = await client.post(
                "/command",
                json={
                    "contract_version": "automation.runtime.command.v1",
                    "command": "restart_service",
                    "capability": "action.restart_service",
                    "target": {"config_id": config.id, "device_id": entry["device_id"]},
                    "params": {"service": "telegraf"},
                },
            )
    finally:
        registry.remove(config.id)
    assert calls == ["telegraf"]
    assert events[0][0] == "runtime.command.requested"
    assert len(events) == 2
    name, payload = events[-1]
    if status is True:
        assert response.json()["status"] == "success"
        assert response.json()["outcome"] == payload["outcome"] == "accepted"
        assert response.json()["restart_verified"] is payload["restart_verified"] is False
        return
    assert name == "runtime.command.failed"
    assert payload["outcome"] == "unknown"
    assert payload["remediation"] == "verify_service_status"
    assert payload["retryable"] is False
    assert response.json()["status"] == "failed"
    assert response.json()["retryable"] is False


@pytest.mark.anyio
@pytest.mark.parametrize(
    "claims",
    [
        {"capability": "device.refresh"},
        {"capability": "action.restart_service", "capability_requirements": ["device.refresh"]},
        {"capability_id": "device.refresh"},
        {},
    ],
)
async def test_refresh_cannot_authorize_restart(runtime_headers, claims) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers=runtime_headers,
    ) as client:
        response = await client.post("/command", json={"command": "restart_service", **claims})
    assert response.status_code == 400
    assert response.json()["detail"]["error"] == "unsupported_capability"


@pytest.mark.anyio
async def test_diagnostic_ping_dispatches_through_runtime_command(monkeypatch, runtime_headers) -> None:
    calls: list[tuple[str, str, int]] = []

    async def diagnostic_ping(config_id: str, *, host: str, count: int):
        calls.append((config_id, host, count))
        return {"result_code": 0, "output": "reply"}

    monkeypatch.setattr(pfsense_service, "diagnostic_ping", diagnostic_ping)
    registry.set(
        "firewall-action",
        {
            "config_id": "firewall-action",
            "device_id": "firewall-action",
            "integration_id": "piphi-network-pfsense",
        },
    )
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=runtime_headers
        ) as client:
            response = await client.post(
                "/command",
                json={
                    "contract_version": "automation.runtime.command.v1",
                    "command": "diagnostic_ping",
                    "target": {
                        "config_id": "firewall-action",
                        "device_id": "firewall-action",
                    },
                    "params": {"host": "1.1.1.1", "count": 2},
                    "capability": "action.diagnostic_ping",
                    "capability_requirements": ["action.diagnostic_ping"],
                },
            )
    finally:
        registry.remove("firewall-action")

    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert response.json()["result_code"] == 0
    assert calls == [("firewall-action", "1.1.1.1", 2)]
