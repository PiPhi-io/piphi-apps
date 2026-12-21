from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from piphi_network_octopus_energy.main import app
from piphi_network_octopus_energy import state
from piphi_network_octopus_energy.tariffs import TariffRates

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "contract-conformance.json").read_text())


@pytest.mark.anyio
async def test_runtime_conforms_to_shared_contract_fixtures(monkeypatch: pytest.MonkeyPatch, runtime_headers) -> None:
    async def fake_fetch(*_args, **_kwargs):
        return TariffRates(
            12.5,
            18.25,
            "2026-11-28T12:30:00+00:00",
            "2026-11-28T12:00:00+00:00",
            "2026-11-28T12:30:00+00:00",
            "2026-11-28T13:00:00+00:00",
            "2026-11-28T12:15:00+00:00",
        )

    monkeypatch.setattr(state, "fetch_rates", fake_fetch)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver", headers=runtime_headers) as client:
        try:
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
            await client.post("/deconfigure/demo-device")


def _assert_required_keys(body: dict[str, Any], keys: list[str], fixture_id: str) -> None:
    for key in keys:
        assert key in body, f"{fixture_id} missing {key}"


def _assert_required_any_keys(body: dict[str, Any], groups: list[list[str]], fixture_id: str) -> None:
    for group in groups:
        assert any(key in body for key in group), f"{fixture_id} missing one of {', '.join(group)}"
