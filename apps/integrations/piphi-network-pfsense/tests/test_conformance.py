from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from piphi_network_pfsense.main import app
from piphi_network_pfsense.pfsense_client import PfSenseSnapshot
from piphi_network_pfsense.state import pfsense_service

FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "contract-conformance.json").read_text()
)


@pytest.mark.anyio
async def test_runtime_conforms_to_shared_contract_fixtures(monkeypatch, runtime_headers) -> None:
    monkeypatch.setenv("PIPHI_PFSENSE_LAB_ALLOW_INSECURE", "true")

    class FakeClient:
        async def read_snapshot(self):
            return PfSenseSnapshot(
                system={
                    "platform": "test",
                    "serial": "TEST-123",
                    "cpu_usage": 10,
                    "mem_usage": 20,
                },
                version={"version": "2.8.1-RELEASE"},
                api_version={"current_version": "2.9.0"},
            )

        async def close(self):
            return None

    monkeypatch.setattr(pfsense_service, "client_factory", lambda _config: FakeClient())
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver", headers=runtime_headers
        ) as client:
            for fixture in FIXTURES["cases"]:
                response = await client.request(
                    fixture["method"],
                    fixture["path"],
                    json=fixture.get("body"),
                )
                assert response.status_code == fixture["status"], fixture["id"]
                body = response.json()
                _assert_required_keys(
                    body, fixture.get("required_keys", []), fixture["id"]
                )
                _assert_required_any_keys(
                    body, fixture.get("required_any_keys", []), fixture["id"]
                )
    finally:
        await pfsense_service.close()


def _assert_required_keys(
    body: dict[str, Any], keys: list[str], fixture_id: str
) -> None:
    for key in keys:
        assert key in body, f"{fixture_id} missing {key}"


def _assert_required_any_keys(
    body: dict[str, Any], groups: list[list[str]], fixture_id: str
) -> None:
    for group in groups:
        assert any(key in body for key in group), (
            f"{fixture_id} missing one of {', '.join(group)}"
        )
