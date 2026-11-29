from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from piphi_runtime_testkit_python import build_runtime_headers

from piphi_network_bermuda_presence.coordinator import PresenceCoordinator
from piphi_network_bermuda_presence.main import app

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "contract-conformance.json").read_text())


@pytest.mark.anyio
async def test_runtime_conforms_to_shared_contract_fixtures(monkeypatch) -> None:
    async def connected_start(coordinator: PresenceCoordinator) -> None:
        coordinator.gateway_available = True

    monkeypatch.setattr(PresenceCoordinator, "start", connected_start)
    transport = httpx.ASGITransport(app=app)
    headers = build_runtime_headers(container_id="bermuda-test", internal_token="bermuda-test-token")
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        try:
            for fixture in FIXTURES["cases"]:
                response = await client.request(
                    fixture["method"],
                    fixture["path"],
                    json=fixture.get("body"),
                    headers=headers,
                )
                assert response.status_code == fixture["status"], fixture["id"]
                body = response.json()
                _assert_required_keys(body, fixture.get("required_keys", []), fixture["id"])
                _assert_required_any_keys(body, fixture.get("required_any_keys", []), fixture["id"])
        finally:
            await client.post("/deconfigure/demo-device", headers=headers)


def _assert_required_keys(body: dict[str, Any], keys: list[str], fixture_id: str) -> None:
    for key in keys:
        assert key in body, f"{fixture_id} missing {key}"


def _assert_required_any_keys(body: dict[str, Any], groups: list[list[str]], fixture_id: str) -> None:
    for group in groups:
        assert any(key in body for key in group), f"{fixture_id} missing one of {', '.join(group)}"
