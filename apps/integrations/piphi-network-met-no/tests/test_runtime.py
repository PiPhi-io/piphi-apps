from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
import asyncio
from piphi_runtime_testkit_python import (
    MockCoreServer,
    assert_entities_response,
    build_config_payload,
    build_config_snapshot,
    build_runtime_headers,
)

from piphi_network_met_no import state
from piphi_network_met_no.main import app
from piphi_network_met_no.provider import FetchResult, ProviderError, location_id
from piphi_network_met_no.schemas import DeviceConfig

PAYLOAD = json.loads((Path(__file__).parent / "fixtures/locationforecast-complete.json").read_text())
NOW = datetime(2026, 3, 29, 1, 30, tzinfo=UTC)


def clear_registry() -> None:
    for config_id in list(state.registry.ids()):
        state.registry.remove(config_id)


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clear_registry()
    monkeypatch.setenv("PIPHI_MET_NO_STATE_PATH", str(tmp_path / "runtime.json"))
    yield
    clear_registry()


def successful_result(now: datetime = NOW) -> FetchResult:
    return FetchResult(PAYLOAD, '"v1"', "Sun, 29 Mar 2026 01:00:00 GMT", now + timedelta(hours=3))


@pytest.mark.anyio
async def test_transactional_reconfigure_keeps_old_entry_on_validation_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state, "UTC_NOW", lambda: NOW)
    monkeypatch.setattr(state.provider, "fetch", lambda **_kwargs: _async_result(successful_result()))
    original = DeviceConfig(id="home", latitude=59.9139, longitude=10.7522, elevation_m=23, timezone="Europe/Oslo")
    await state.apply_config(original)
    old = state.registry.get("home")
    async def fail(**_kwargs):
        raise ProviderError("forbidden", 403)
    monkeypatch.setattr(state.provider, "fetch", fail)
    changed = DeviceConfig(id="home", latitude=60.0, longitude=11.0, elevation_m=100)
    with pytest.raises(HTTPException) as raised:
        await state.apply_config(changed)
    assert raised.value.status_code == 502
    assert state.registry.get("home") == old
    assert state.registry.get("home")["location_id"] == location_id(59.9139, 10.7522, 23)


async def _async_result(value):
    return value


@pytest.mark.anyio
async def test_failure_preserves_last_good_then_recovery_clears_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [NOW]
    monkeypatch.setattr(state, "UTC_NOW", lambda: clock[0])
    monkeypatch.setattr(state.provider, "fetch", lambda **_kwargs: _async_result(successful_result(clock[0])))
    await state.apply_config(DeviceConfig(id="home", latitude=59.9139, longitude=10.7522, elevation_m=23, timezone="Europe/Oslo"))
    entry = state.registry.get("home")
    current = state._state_for("home")["current"]
    async def unavailable(**_kwargs):
        raise ProviderError("server_error", 503)
    monkeypatch.setattr(state.provider, "fetch", unavailable)
    clock[0] += timedelta(hours=3)
    failed = await state.refresh_entry(entry)
    assert failed["data_stale"] is True and failed["current"] == current
    monkeypatch.setattr(state.provider, "fetch", lambda **_kwargs: _async_result(successful_result(clock[0])))
    clock[0] = datetime.fromisoformat(entry["next_fetch_at"])
    recovered = await state.refresh_entry(entry)
    assert recovered["connected"] is True and recovered["data_stale"] is False
    assert any(event["event_type"] == "weather.forecast.recovered" for event in state.registry.recent_events)


def test_restart_restores_last_good_as_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    config = DeviceConfig(id="home", latitude=59.9139, longitude=10.7522, elevation_m=23)
    entry = state.make_entry(config)
    state.registry.set("home", entry)
    state.registry.update_state("home", {"connected": True, "data_stale": False, "current": {"temperature_c": 4}}, device_id=entry["device_id"])
    state._persist()
    clear_registry()
    assert state.restore_persisted_state() == 1
    restored = state._state_for("home")
    assert restored["current"]["temperature_c"] == 4
    assert restored["connected"] is False and restored["data_stale"] is True


@pytest.mark.anyio
async def test_restart_restores_multiple_locations_independently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    monkeypatch.setattr(state, "UTC_NOW", lambda: NOW)
    monkeypatch.setattr(
        state.provider,
        "fetch",
        lambda **_kwargs: _async_result(successful_result()),
    )
    configs = [
        DeviceConfig(
            id="oslo",
            latitude=59.9139,
            longitude=10.7522,
            elevation_m=23,
        ),
        DeviceConfig(
            id="bergen",
            latitude=60.3913,
            longitude=5.3221,
            elevation_m=12,
        ),
    ]

    for config in configs:
        await state.apply_config(config)
    expected_devices = {
        config.id: location_id(
            config.latitude, config.longitude, config.elevation_m
        )
        for config in configs
    }

    clear_registry()
    assert state.restore_persisted_state() == 2

    headers = build_runtime_headers(
        container_id="testkit-container", internal_token="runtime-token"
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/state", headers=headers)

    assert response.status_code == 200
    entries = response.json()["entries"]
    assert set(entries) == {"oslo", "bergen"}
    for config_id, device_id in expected_devices.items():
        entry = entries[config_id]
        restored = entry["latest_state"]
        assert entry["device_id"] == device_id
        assert restored["connected"] is False
        assert restored["data_stale"] is True
        assert restored["stale_reason"] == "restored_last_good"


@pytest.mark.anyio
async def test_runtime_testkit_config_entities_and_redacted_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    monkeypatch.setattr(state, "UTC_NOW", lambda: NOW)
    monkeypatch.setattr(state.provider, "fetch", lambda **_kwargs: _async_result(successful_result()))
    mock_core = MockCoreServer()
    original_url = state.telemetry.core_base_url
    state.telemetry.core_base_url = mock_core.base_url
    payload = build_config_payload(config_id="testkit-home", device_id="caller-device", container_id="testkit-container", integration_id="piphi-network-met-no", extra={"latitude":59.9139,"longitude":10.7522,"elevation_m":23,"timezone":"Europe/Oslo","alias":"Private home"})
    headers = build_runtime_headers(container_id="testkit-container", internal_token="runtime-token")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            configured = await client.post("/config", json=payload, headers=headers)
            assert configured.status_code == 200, configured.text
            for _ in range(100):
                if mock_core.telemetry_requests:
                    break
                await asyncio.sleep(0.01)
            delivery = mock_core.assert_telemetry_sent(device_id=location_id(59.9139, 10.7522, 23))
            assert delivery.json_body["metrics"]["temperature_c"] == 4.0
            entities = assert_entities_response((await client.get("/entities", headers=headers)).json())["entities"]
            assert entities[0]["config_id"] == "testkit-home"
            assert entities[0]["device_id"] == location_id(59.9139, 10.7522, 23)
            diagnostics = (await client.get("/diagnostics", headers=headers)).text
            assert "59.9139" not in diagnostics and "10.7522" not in diagnostics and "Private home" not in diagnostics
    finally:
        state.telemetry.core_base_url = original_url
        mock_core.shutdown()


@pytest.mark.anyio
async def test_config_sync_replaces_removed_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    monkeypatch.setattr(state, "UTC_NOW", lambda: NOW)
    monkeypatch.setattr(
        state.provider,
        "fetch",
        lambda **_kwargs: _async_result(successful_result()),
    )
    headers = build_runtime_headers(
        container_id="testkit-container", internal_token="runtime-token"
    )
    old = build_config_payload(
        config_id="old-home",
        container_id="testkit-container",
        integration_id="piphi-network-met-no",
        extra={"latitude": 59.9139, "longitude": 10.7522, "elevation_m": 23},
    )
    new = build_config_payload(
        config_id="new-home",
        container_id="testkit-container",
        integration_id="piphi-network-met-no",
        extra={"latitude": 60.3913, "longitude": 5.3221, "elevation_m": 12},
    )
    snapshot = build_config_snapshot(
        configs=[new],
        container_id="testkit-container",
        integration_id="piphi-network-met-no",
        generation=2,
    )
    mock_core = MockCoreServer()
    original_url = state.telemetry.core_base_url
    state.telemetry.core_base_url = mock_core.base_url

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.post("/config", json=old, headers=headers)).status_code == 200
            response = await client.post(
                "/config/sync", json=snapshot, headers=headers
            )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["status"] == "synced"
        assert body["generation"] == 2
        assert body["applied"] == ["new-home"]
        assert body["removed"] == ["old-home"]
        assert body["active_config_ids"] == ["new-home"]
        assert state.registry.ids() == ["new-home"]
    finally:
        state.telemetry.core_base_url = original_url
        mock_core.shutdown()


@pytest.mark.anyio
async def test_refresh_command_respects_provider_polling_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    monkeypatch.setattr(state, "UTC_NOW", lambda: NOW)
    fetches = 0

    async def fetch(**_kwargs):
        nonlocal fetches
        fetches += 1
        return successful_result()

    monkeypatch.setattr(state.provider, "fetch", fetch)
    headers = build_runtime_headers(
        container_id="testkit-container", internal_token="runtime-token"
    )
    payload = build_config_payload(
        config_id="home",
        container_id="testkit-container",
        integration_id="piphi-network-met-no",
        extra={"latitude": 59.9139, "longitude": 10.7522, "elevation_m": 23},
    )
    mock_core = MockCoreServer()
    original_url = state.telemetry.core_base_url
    state.telemetry.core_base_url = mock_core.base_url

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.post("/config", json=payload, headers=headers)).status_code == 200
            response = await client.post(
                "/command",
                headers=headers,
                json={
                    "contract_version": "automation.runtime.command.v1",
                    "command": "refresh",
                    "config_id": "home",
                    "capability": "device.refresh",
                },
            )

        assert response.status_code == 200, response.text
        assert response.json()["deferred_until"] == (NOW + timedelta(hours=3)).isoformat()
        assert fetches == 1
    finally:
        state.telemetry.core_base_url = original_url
        mock_core.shutdown()


@pytest.mark.anyio
async def test_state_refresh_bounds_concurrent_provider_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    clock = [NOW]
    monkeypatch.setattr(state, "UTC_NOW", lambda: clock[0])
    refresh_phase = False
    active = 0
    peak_active = 0
    refreshed = 0

    async def fetch(**_kwargs):
        nonlocal active, peak_active, refreshed
        if refresh_phase:
            active += 1
            refreshed += 1
            peak_active = max(peak_active, active)
            await asyncio.sleep(0.02)
            active -= 1
        return successful_result(clock[0])

    monkeypatch.setattr(state.provider, "fetch", fetch)
    headers = build_runtime_headers(
        container_id="testkit-container", internal_token="runtime-token"
    )
    mock_core = MockCoreServer()
    original_url = state.telemetry.core_base_url
    state.telemetry.core_base_url = mock_core.base_url

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            for index in range(8):
                payload = build_config_payload(
                    config_id=f"location-{index}",
                    container_id="testkit-container",
                    integration_id="piphi-network-met-no",
                    extra={
                        "latitude": 50.0 + index,
                        "longitude": 10.0 + index,
                        "elevation_m": index,
                    },
                )
                response = await client.post(
                    "/config", json=payload, headers=headers
                )
                assert response.status_code == 200, response.text

            refresh_phase = True
            clock[0] += timedelta(hours=3)
            response = await client.get(
                "/state",
                params={"refresh": "true", "refresh_request_id": "bounded-refresh"},
                headers=headers,
            )
            for _ in range(200):
                if len(mock_core.telemetry_requests) >= 16:
                    break
                await asyncio.sleep(0.01)

        assert response.status_code == 200, response.text
        assert response.json()["refresh"]["status"] == "refreshed"
        assert refreshed == 8
        assert peak_active == 4
        assert len(mock_core.telemetry_requests) == 16
    finally:
        state.telemetry.core_base_url = original_url
        mock_core.shutdown()
