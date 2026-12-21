from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from piphi_runtime_testkit_python import build_config_payload

from piphi_modbus_rtu_sidecar import state
from piphi_modbus_rtu_sidecar.main import app


FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "contract-conformance.json").read_text())


@pytest.mark.anyio
async def test_runtime_conforms_to_shared_contract_fixtures(
    monkeypatch, scripted_session_factory, bearer_headers
) -> None:
    monkeypatch.setattr(state, "session_factory", scripted_session_factory)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        for fixture in FIXTURES["cases"]:
            payload = fixture.get("body")
            if fixture["id"] == "config":
                payload = build_config_payload(
                    config_id=str(payload.get("id", "demo-device")),
                    extra=payload,
                )
            response = await client.request(
                fixture["method"],
                fixture["path"],
                json=payload,
                headers=bearer_headers,
            )
            assert response.status_code == fixture["status"], fixture["id"]
            body = response.json()
            _assert_required_keys(body, fixture.get("required_keys", []), fixture["id"])
            _assert_required_any_keys(body, fixture.get("required_any_keys", []), fixture["id"])
        await state.remove_config("demo-device")


def _assert_required_keys(body: dict[str, Any], keys: list[str], fixture_id: str) -> None:
    for key in keys:
        assert key in body, f"{fixture_id} missing {key}"


def _assert_required_any_keys(body: dict[str, Any], groups: list[list[str]], fixture_id: str) -> None:
    for group in groups:
        assert any(key in body for key in group), f"{fixture_id} missing one of {', '.join(group)}"
