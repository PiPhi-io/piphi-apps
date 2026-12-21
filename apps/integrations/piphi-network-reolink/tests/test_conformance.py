from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from piphi_network_reolink import state
from piphi_network_reolink.main import app

FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "contract-conformance.json").read_text()
)


@pytest.mark.anyio
async def test_runtime_conforms_to_shared_contract_fixtures(monkeypatch, runtime_headers) -> None:
    class FakeClient:
        async def refresh(self):
            return {
                "connected": True,
                "camera_count": 1,
                "name": "Demo camera",
                "model": "RLC-Test",
                "hardware": "IPC-Test",
                "firmware": "v1",
                "hardware_id": "demo-hardware",
                "is_nvr": False,
                "is_battery": False,
                "channels": [],
            }

        async def close(self):
            return None

    async def connect(**_kwargs):
        return FakeClient()

    monkeypatch.setattr(state.runtime_data, "client_connector", connect)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers=runtime_headers) as client:
            for fixture in FIXTURES["cases"]:
                response = await client.request(
                    fixture["method"],
                    fixture["path"],
                    json=fixture.get("body"),
                )
                assert response.status_code == fixture["status"], fixture["id"]
                body = response.json()
                _assert_required_keys(body, fixture.get("required_keys", []), fixture["id"])
                _assert_required_any_keys(body, fixture.get("required_any_keys", []), fixture["id"])
    finally:
        await state.remove_config("demo-device")


def _assert_required_keys(body: dict[str, Any], keys: list[str], fixture_id: str) -> None:
    for key in keys:
        assert key in body, f"{fixture_id} missing {key}"


def _assert_required_any_keys(
    body: dict[str, Any], groups: list[list[str]], fixture_id: str
) -> None:
    for group in groups:
        assert any(key in body for key in group), f"{fixture_id} missing one of {', '.join(group)}"
