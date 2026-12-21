from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import httpx
from pyipp import (
    IPPConnectionError,
    IPPParseError,
    IPPResponseError,
    IPPVersionNotSupportedError,
    Printer,
)
import pytest

from piphi_network_ipp import state
from piphi_network_ipp.client import normalize_printer
from piphi_network_ipp.main import app

from .helpers import RUNTIME_HEADERS, FakeClient, ipp_fixture

FIXTURES = Path(__file__).parent / "fixtures" / "ipp"
IPP_FAILURE_TYPES = (
    IPPConnectionError,
    IPPParseError,
    IPPResponseError,
    IPPVersionNotSupportedError,
)


def load_printer(name: str) -> Printer:
    """Load an anonymized Get-Printer-Attributes fixture through aioipp."""
    return Printer.from_dict(json.loads((FIXTURES / name).read_text()))


def test_full_fixture_normalizes_stable_identity_markers_and_counters() -> None:
    snapshot = ipp_fixture("full.json")

    assert snapshot.uuid == "cfe92100-67c4-11d4-a45f-f8d027761251"
    assert snapshot.serial == "555534593035345555"
    assert (snapshot.manufacturer, snapshot.model) == ("TEST", "HA-1000 Series")
    assert snapshot.state == "idle"
    assert snapshot.markers[0] == {
        "id": 0,
        "name": "Black ink",
        "type": "ink-cartridge",
        "color": "#000000",
        "level_percent": 58,
        "low_level_percent": 10,
        "high_level_percent": 100,
    }
    assert snapshot.counters == {
        "pages_completed": 1234,
        "impressions_completed": 2468,
        "media_sheets_completed": 1234,
        "monochrome_impressions_completed": 1500,
        "color_impressions_completed": 968,
    }


def test_marker_fixture_normalizes_out_of_range_levels_as_unknown() -> None:
    snapshot = ipp_fixture("marker-edge-values.json")

    assert snapshot.state == "stopped"
    assert snapshot.reasons == ("marker-supply-empty-error",)
    levels = {
        marker["name"]: (
            marker["level_percent"],
            marker["low_level_percent"],
            marker["high_level_percent"],
        )
        for marker in snapshot.markers
    }
    assert levels == {
        "Unknown supply": (None, None, None),
        "Overfull supply": (None, 10, 100),
    }


@pytest.mark.anyio
async def test_supported_but_unknown_fixture_counters_remain_exposed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snapshot = ipp_fixture("sparse-supported.json")
    monkeypatch.setattr(state, "client_factory", lambda _config: FakeClient([snapshot]))

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime", headers=RUNTIME_HEADERS) as client:
        configured = await client.post(
            "/config",
            json={"id": "sparse", "uri": "ipp://printer.local:631/ipp/print"},
        )
        assert configured.status_code == 200, configured.text
        entity = (await client.get("/entities")).json()["entities"][0]
        current = (await client.get("/state")).json()

    assert set(entity["capabilities"]) >= {
        "pages_completed",
        "impressions_completed",
        "monochrome_impressions_completed",
        "color_impressions_completed",
    }
    assert "media_sheets_completed" not in entity["capabilities"]
    assert "media-needed" in str(current)
    assert "marker-supply-low-warning" in str(current)


@pytest.mark.anyio
async def test_fixture_without_uuid_is_rejected_without_creating_runtime_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    printer = load_printer("without-uuid.json")

    class FixtureClient:
        async def fetch(self):
            return normalize_printer(printer)

        async def close(self):
            return None

    monkeypatch.setattr(state, "client_factory", lambda _config: FixtureClient())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime", headers=RUNTIME_HEADERS) as client:
        response = await client.post(
            "/config",
            json={"id": "missing-uuid", "uri": "ipp://printer.local:631/ipp/print"},
        )
        entities = (await client.get("/entities")).json()["entities"]

    assert response.status_code == 502
    assert response.json() == {"detail": "IPP printer validation failed"}
    assert entities[0]["id"] == "ipp-printer"
    assert state.registry.ids() == []


@pytest.mark.anyio
async def test_supported_counter_becomes_unknown_when_a_later_response_omits_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial = ipp_fixture("full.json")
    missing = replace(
        initial,
        counters={**initial.counters, "pages_completed": None},
    )
    monkeypatch.setattr(
        state,
        "client_factory",
        lambda _config: FakeClient([initial, missing]),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime", headers=RUNTIME_HEADERS) as client:
        configured = await client.post(
            "/config",
            json={"id": "changing", "uri": "ipp://printer.local:631/ipp/print"},
        )
        assert configured.status_code == 200, configured.text
        command = await client.post(
            "/command",
            json={
                "contract_version": "automation.runtime.command.v1",
                "command": "refresh",
                "config_id": "changing",
                "capability": "device.refresh",
                "params": {},
            },
        )
        assert command.status_code == 200, command.text
        refreshed = (await client.get("/state")).json()
        entity = (await client.get("/entities")).json()["entities"][0]

    current = refreshed["entries"]["changing"]["latest_state"]
    assert current["pages_completed"] is None
    assert "pages_completed" in entity["capabilities"]


@pytest.mark.anyio
@pytest.mark.parametrize("failure_type", IPP_FAILURE_TYPES)
async def test_update_error_matrix_preserves_last_good_fixture_state(
    monkeypatch: pytest.MonkeyPatch,
    failure_type: type[Exception],
) -> None:
    initial = ipp_fixture("full.json")
    monkeypatch.setattr(
        state,
        "client_factory",
        lambda _config: FakeClient([initial, failure_type("fixture failure")]),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime", headers=RUNTIME_HEADERS) as client:
        configured = await client.post(
            "/config",
            json={"id": "error-matrix", "uri": "ipp://printer.local:631/ipp/print"},
        )
        assert configured.status_code == 200, configured.text
        command = await client.post(
            "/command",
            json={
                "contract_version": "automation.runtime.command.v1",
                "command": "refresh",
                "config_id": "error-matrix",
                "capability": "device.refresh",
                "params": {},
            },
        )
        current = (await client.get("/state")).json()["entries"]["error-matrix"][
            "latest_state"
        ]

    assert command.json()["status"] == "failed"
    assert current["available"] is False
    assert current["pages_completed"] == 1234
    assert current["failure_category"] == failure_type.__name__


@pytest.mark.anyio
@pytest.mark.parametrize("failure_type", IPP_FAILURE_TYPES)
async def test_configuration_error_matrix_creates_no_partial_entry(
    monkeypatch: pytest.MonkeyPatch,
    failure_type: type[Exception],
) -> None:
    monkeypatch.setattr(
        state,
        "client_factory",
        lambda _config: FakeClient([failure_type("fixture failure")]),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime", headers=RUNTIME_HEADERS) as client:
        response = await client.post(
            "/config",
            json={"id": "failed-config", "uri": "ipp://printer.local:631/ipp/print"},
        )

    assert response.status_code == 502
    assert response.json() == {"detail": "IPP printer validation failed"}
    assert state.registry.ids() == []


@pytest.mark.anyio
async def test_diagnostics_snapshot_is_structured_and_contains_no_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        state,
        "client_factory",
        lambda _config: FakeClient([ipp_fixture("full.json")]),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://runtime", headers=RUNTIME_HEADERS) as client:
        configured = await client.post(
            "/config",
            json={
                "id": "diagnostics",
                "uri": "ipp://printer.local:631/ipp/print",
                "username": "fixture-user",
                "password": "fixture-canary",
            },
        )
        assert configured.status_code == 200, configured.text
        response = await client.get("/diagnostics")

    assert response.status_code == 200
    diagnostics = response.json()
    assert isinstance(diagnostics, dict)
    assert diagnostics["diagnostics"]["active_config_ids"] == ["diagnostics"]
    entry = diagnostics["diagnostics"]["entries"]["diagnostics"]
    summary = {
        key: entry[key]
        for key in ("device_id", "manufacturer", "model", "transport")
    }
    assert summary == {
        "device_id": "ipp-cfe92100-67c4-11d4-a45f-f8d027761251",
        "manufacturer": "TEST",
        "model": "HA-1000 Series",
        "transport": "ipp",
    }
    rendered = response.text
    assert "fixture-user" not in rendered
    assert "fixture-canary" not in rendered
