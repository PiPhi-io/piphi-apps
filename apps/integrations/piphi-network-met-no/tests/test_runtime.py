from __future__ import annotations

import json
import os
from unittest.mock import AsyncMock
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
from piphi_network_met_no.provider import FetchResult, MetNoClient, ProviderError, location_id, retry_deadline
from piphi_network_met_no.schemas import DeviceConfig

PAYLOAD = json.loads((Path(__file__).parent / "fixtures/locationforecast-complete.json").read_text())
NOW = datetime(2026, 3, 29, 1, 30, tzinfo=UTC)


def clear_registry() -> None:
    for config_id in list(state.registry.ids()):
        state.registry.remove(config_id)


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    clear_registry()
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "testkit-container")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    monkeypatch.setenv("PIPHI_MET_NO_STATE_PATH", str(tmp_path / "runtime.json"))
    monkeypatch.setenv("PIPHI_AUTOMATION_LEDGER_PATH", str(tmp_path / "actions.sqlite3"))
    monkeypatch.setattr(state.automations, "idempotency_store", None)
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


@pytest.fixture
async def forecast_client(monkeypatch):
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "runtime-token")
    monkeypatch.setattr(state, "UTC_NOW", lambda: NOW)
    monkeypatch.setattr(state.provider, "fetch", lambda **_: _async_result(successful_result()))
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_: None)
    headers = build_runtime_headers(container_id="testkit-container", internal_token="runtime-token")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test", headers=headers) as client:
        assert (await client.get("/entities")).json()["entities"] == []
        payload = build_config_payload(
            config_id="home", device_id="caller", container_id="testkit-container",
            integration_id="piphi-network-met-no",
            extra={"latitude": 59.9139, "longitude": 10.7522, "elevation_m": 23},
        )
        assert (await client.post("/config", json=payload)).status_code == 200
        yield client


@pytest.mark.anyio
async def test_dynamic_location_inventory_and_capability_bounds(forecast_client):
    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text(encoding="utf-8"))
    body = (await forecast_client.get("/entities")).json()
    row, = body["entities"]
    assert row["id"] == row["device_id"] == location_id(59.9139, 10.7522, 23)
    assert row["config_id"] == "home"
    assert body["capabilities"] == manifest["capabilities"]
    assert row["capabilities"] == list(manifest["capabilities"])
    assert [cmd["id"] for cmd in row["available_commands"]] == list(manifest["commands"]) == ["refresh"]
    assert row["available_commands"][0]["args_schema"] == {}
    for target in ({"config_id": "home"}, {"config_id": "home", "device_id": row["id"], "entity_id": row["id"]}):
        response = await forecast_client.post("/command", json={
            "contract_version": "automation.runtime.command.v1", "command": "refresh", "target": target,
        })
        assert response.status_code == 200 and response.json()["device_id"] == row["id"]
    assert (await forecast_client.post("/deconfigure", json={"config_id": "home"})).status_code == 200
    assert (await forecast_client.get("/entities")).json()["entities"] == []
    assert manifest["entities"] == [] and "entities" in manifest["api"]["required"]
    assert manifest["entity_mode"] == "dynamic"


@pytest.mark.anyio
@pytest.mark.skipif(not os.getenv("PIPHI_TEST_CORE_CONSUMER"), reason="requires Core on PYTHONPATH")
async def test_core_validates_location_refresh_before_dispatch(forecast_client):
    from integrations.config_router_command_validation import validate_dashboard_command
    from integrations.schema import RuntimeEntitiesResponse
    from models.models import Integration, IntegrationContainer
    from users.automation.resources.entities import _capabilities

    manifest = json.loads((Path(__file__).parents[1] / "manifest.json").read_text(encoding="utf-8"))
    inventory = RuntimeEntitiesResponse.model_validate_json((await forecast_client.get("/entities")).content)
    location, = inventory.entities
    command, = location.available_commands
    assert "args_schema" in command.model_fields_set and command.args_schema == {}
    target = {"config_id": location.config_id, "device_id": location.device_id}
    assert "refresh" in _capabilities({}, manifest, inventory=inventory, **target)
    target["entity_id"] = location.id
    descriptor = await validate_dashboard_command(
        integration=Integration(repo="piphi-network-met-no", manifest=manifest),
        container=IntegrationContainer(host_ip="127.0.0.1", host_port=8090),
        http_client=forecast_client, command_name="refresh", args={}, **target,
    )
    response = await forecast_client.post("/command", json={
        "contract_version": "automation.runtime.command.v1", "command": descriptor["id"],
        "target": target, "params": {},
    })
    response.raise_for_status()
    result = response.json()
    assert result["status"] == "success" and result["device_id"] == location.device_id
    assert result["deferred_until"] == (NOW + timedelta(hours=3)).isoformat()


@pytest.mark.anyio
async def test_forecast_arrays_remain_readable_but_stale_on_outage(forecast_client, monkeypatch):
    root = Path(__file__).parents[1]
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    catalog = json.loads((root / "capability-catalog.json").read_text(encoding="utf-8"))
    before = (await forecast_client.get("/state")).json()["entries"]["home"]["latest_state"]

    async def unavailable(**_):
        raise ProviderError("server_error", 503)

    monkeypatch.setattr(state.provider, "fetch", unavailable)
    monkeypatch.setattr(state, "UTC_NOW", lambda: NOW + timedelta(hours=4))
    await state.refresh_entry(state.registry.get("home"))
    after = (await forecast_client.get("/state")).json()["entries"]["home"]["latest_state"]
    assert before["data_stale"] is False and after["data_stale"] is True
    for key in ("hourly_forecast", "daily_forecast"):
        assert isinstance(before[key], list) and before[key] and after[key] == before[key]
        assert key not in manifest["commands"]
        assert manifest["capabilities"][key] == {"kind": "sensor", "unit": "forecast[]"}
        assert next(c["kind"] for c in catalog["capabilities"] if c["id"] == key) == "sensor"
    assert manifest["marketplace"]["offline_support"] == "partial"


@pytest.mark.anyio
@pytest.mark.parametrize("selector", [
    {"device_id": "caller"}, {"target": {"device_id": "met-no-location"}},
    {"target": {"entity_id": "invented"}}, {"target": {"config_id": "other"}},
    {"target": "invented"},
])
async def test_refresh_rejects_fabricated_target(forecast_client, selector):
    command = {"contract_version": "automation.runtime.command.v1", "command": "refresh", "config_id": "home"}
    response = await forecast_client.post("/command", json={**command, **selector})
    assert response.status_code == 404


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


@pytest.mark.anyio
async def test_error_quota_and_recovery_state_machine_uses_controlled_deadlines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [NOW]
    monkeypatch.setattr(state, "UTC_NOW", lambda: clock[0])
    monkeypatch.setattr(
        state,
        "retry_deadline",
        lambda headers, now, failures: retry_deadline(
            headers, now, failures, jitter=lambda _a, _b: 0
        ),
    )
    responses: list[FetchResult | ProviderError] = [successful_result(clock[0])]

    async def fetch(**_kwargs):
        result = responses.pop(0)
        if isinstance(result, ProviderError):
            raise result
        return result

    monkeypatch.setattr(state.provider, "fetch", fetch)
    await state.apply_config(
        DeviceConfig(id="home", latitude=59.9139, longitude=10.7522, elevation_m=23)
    )
    entry = state.registry.get("home")
    last_good = state._state_for("home")["current"]
    sequence = [
        (ProviderError("bad_request", 400), timedelta(hours=3, minutes=1)),
        (ProviderError("forbidden", 403), timedelta(hours=3, minutes=2)),
        (
            ProviderError(
                "rate_limited",
                429,
                {"Retry-After": "18000"},
            ),
            timedelta(hours=5),
        ),
        (
            ProviderError(
                "server_error",
                503,
            ),
            timedelta(hours=6),
        ),
    ]

    for failure, expected_delay in sequence:
        clock[0] = datetime.fromisoformat(entry["next_fetch_at"])
        expected = clock[0] + expected_delay
        if failure.kind == "server_error":
            failure.headers["Expires"] = expected.strftime("%a, %d %b %Y %H:%M:%S GMT")
        responses.append(failure)
        stale = await state.refresh_entry(entry)
        assert stale["connected"] is False
        assert stale["data_stale"] is True
        assert stale["current"] == last_good
        assert stale["provider_status"] == failure.status
        assert stale["stale_reason"] == failure.kind
        assert datetime.fromisoformat(entry["next_fetch_at"]) == expected
        calls_before = len(responses)
        clock[0] = expected - timedelta(seconds=1)
        assert await state.refresh_entry(entry) == stale
        assert len(responses) == calls_before

    clock[0] = datetime.fromisoformat(entry["next_fetch_at"])
    responses.append(successful_result(clock[0]))
    recovered = await state.refresh_entry(entry)
    assert recovered["connected"] is True
    assert recovered["data_stale"] is False
    assert entry["failures"] == 0


@pytest.mark.anyio
async def test_etag_cache_persists_across_restart_and_corruption_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [NOW]
    monkeypatch.setattr(state, "UTC_NOW", lambda: clock[0])
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=PAYLOAD,
                headers={
                    "ETag": '"persisted-v1"',
                    "Last-Modified": "Sun, 29 Mar 2026 01:00:00 GMT",
                },
            )
        if len(requests) in (2, 3):
            return httpx.Response(304, headers={"ETag": '"persisted-v1"'})
        return httpx.Response(200, json=PAYLOAD, headers={"ETag": '"recovered-v2"'})

    monkeypatch.setattr(
        state,
        "provider",
        MetNoClient(httpx.AsyncClient(transport=httpx.MockTransport(handler))),
    )
    await state.apply_config(
        DeviceConfig(id="home", latitude=59.9139, longitude=10.7522, elevation_m=23)
    )
    state_path = Path(os.environ["PIPHI_MET_NO_STATE_PATH"])
    persisted = json.loads(state_path.read_text())
    assert persisted["entries"]["home"]["cache"]["etag"] == '"persisted-v1"'

    clear_registry()
    assert state.restore_persisted_state() == 1
    entry = state.registry.get("home")
    clock[0] = datetime.fromisoformat(entry["next_fetch_at"])
    revalidated = await state.refresh_entry(entry)
    assert revalidated["provider_revalidated"] is True
    assert revalidated["data_stale"] is False
    assert requests[1].headers["If-None-Match"] == '"persisted-v1"'
    assert requests[1].headers["If-Modified-Since"] == "Sun, 29 Mar 2026 01:00:00 GMT"

    persisted = json.loads(state_path.read_text())
    persisted["entries"]["home"]["cache"]["payload"] = {}
    state_path.write_text(json.dumps(persisted))
    state_path.chmod(0o600)
    clear_registry()
    assert state.restore_persisted_state() == 1
    entry = state.registry.get("home")
    clock[0] = datetime.fromisoformat(entry["next_fetch_at"])
    recovered = await state.refresh_entry(entry)
    assert recovered["connected"] is True
    assert recovered["data_stale"] is False
    assert recovered["provider_revalidated"] is False
    assert entry["cache"]["etag"] == '"recovered-v2"'
    assert requests[2].headers["If-None-Match"] == '"persisted-v1"'
    assert "If-None-Match" not in requests[3].headers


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
            runtime_state = (await client.get("/state", headers=headers)).json()["entries"]["testkit-home"]["latest_state"]
            assert runtime_state["attribution"] == "Data from MET Norway (CC BY 4.0)"
            assert runtime_state["license_url"] == "https://creativecommons.org/licenses/by/4.0/"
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


@pytest.mark.anyio
async def test_inflight_refresh_cannot_resurrect_removed_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [NOW]
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_: None)
    started = asyncio.Event()
    release = asyncio.Event()
    blocked = False
    monkeypatch.setattr(state, "UTC_NOW", lambda: clock[0])

    async def fetch(**_kwargs):
        nonlocal blocked
        if blocked:
            started.set()
            await release.wait()
        return successful_result(clock[0])

    monkeypatch.setattr(state.provider, "fetch", fetch)
    await state.apply_config(DeviceConfig(id="home", latitude=59.9139, longitude=10.7522, elevation_m=23))
    entry = state.registry.get("home")
    clock[0] += timedelta(hours=3)
    blocked = True
    refresh = asyncio.create_task(state.refresh_entry(entry))
    await started.wait()
    assert await state.remove_config("home") is True
    release.set()
    with pytest.raises(HTTPException) as obsolete:
        await refresh
    assert obsolete.value.status_code == 409
    assert state.registry.get("home") is None
    assert json.loads(Path(os.environ["PIPHI_MET_NO_STATE_PATH"]).read_text())["entries"] == {}


@pytest.mark.anyio
async def test_inflight_refresh_cannot_overwrite_reconfigured_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [NOW]
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_: None)
    started = asyncio.Event()
    release = asyncio.Event()
    block_old_refresh = False
    monkeypatch.setattr(state, "UTC_NOW", lambda: clock[0])

    async def fetch(**kwargs):
        if block_old_refresh and kwargs["latitude"] == 59.9139:
            started.set()
            await release.wait()
        return successful_result(clock[0])

    monkeypatch.setattr(state.provider, "fetch", fetch)
    await state.apply_config(DeviceConfig(id="home", latitude=59.9139, longitude=10.7522, elevation_m=23))
    old_entry = state.registry.get("home")
    clock[0] += timedelta(hours=3)
    block_old_refresh = True
    refresh = asyncio.create_task(state.refresh_entry(old_entry))
    await started.wait()
    await state.apply_config(DeviceConfig(id="home", latitude=60.3913, longitude=5.3221, elevation_m=12))
    replacement = state.registry.get("home")
    release.set()
    with pytest.raises(HTTPException) as obsolete:
        await refresh
    assert obsolete.value.status_code == 409
    assert state.registry.get("home") is replacement
    assert replacement["location_id"] == location_id(60.3913, 5.3221, 12)
    persisted = json.loads(Path(os.environ["PIPHI_MET_NO_STATE_PATH"]).read_text())
    assert persisted["entries"]["home"]["config"]["latitude"] == 60.3913


REFRESH = {"command": "refresh", "config_id": "home"}
KEY = {"X-PiPhi-Idempotency-Key": "receipt"}


@pytest.mark.anyio
@pytest.mark.parametrize("outage", [True, False])
async def test_command_rejects_overtaken_success_and_outage(forecast_client, monkeypatch, outage):
    old = state.registry.get("home")
    old["next_fetch_at"] = NOW.isoformat()
    started, release = asyncio.Event(), asyncio.Event()

    async def fetch(**kwargs):
        if kwargs["latitude"] == 59.9139:
            started.set()
            await release.wait()
            if outage:
                raise ProviderError("server_error", 503)
        return successful_result()

    monkeypatch.setattr(state.provider, "fetch", fetch)
    pending = asyncio.create_task(forecast_client.post("/command", json=REFRESH, headers=KEY))
    try:
        await asyncio.wait_for(started.wait(), 3)
        await state.apply_config(DeviceConfig(id="home", latitude=61, longitude=10, elevation_m=1))
        state.registry.state_snapshots["home"]["state"]["private"] = "replacement-weather"
    finally:
        release.set()
    result = await pending
    assert result.status_code == 409
    assert "replacement-weather" not in result.text
    assert state._state_for("home")["private"] == "replacement-weather"
    monkeypatch.setattr(state.provider, "fetch", lambda **_: pytest.fail("obsolete entry fetched"))
    with pytest.raises(HTTPException) as obsolete:
        await state.refresh_entry(old, force_due=True)
    assert obsolete.value.status_code == 409


@pytest.mark.anyio
@pytest.mark.parametrize("change", ["target", "location", "timezone", "owner", "legacy", "args"])
async def test_receipt_is_bound_to_owner_and_original_configuration(
    forecast_client, monkeypatch, change,
):
    from piphi_runtime_kit_python import AutomationActionResult

    home = state.registry.get("home")
    state.registry.state_snapshots["home"]["state"]["private"] = "original-weather"
    if change == "legacy":
        legacy = AutomationActionResult.success(
            config_id="home", device_id=home["device_id"], state=state._state_for("home")
        )
        await state.scoped_automations().idempotency_store.put("refresh:receipt", legacy)
    else:
        first = await forecast_client.post("/command", headers=KEY, json=REFRESH)
        assert first.status_code == 200 and first.json()["state"]["private"] == "original-weather"
        state.automations.idempotency_store = None  # reopen the durable ledger
        replay = await forecast_client.post("/command", json={**REFRESH, "idempotency_key": "receipt"})
        assert replay.status_code == 200 and replay.json()["replayed"]
    target = "home"
    if change == "target":
        target = "office"
        await state.apply_config(DeviceConfig(id=target, latitude=62, longitude=10, elevation_m=1))
    elif change in ("location", "timezone"):
        updates = {"latitude": 62} if change == "location" else {"timezone": "Europe/Oslo"}
        await state.apply_config(DeviceConfig.model_validate({**home["config"], **updates}))
    elif change == "owner":
        clear_registry()
        monkeypatch.setenv("PIPHI_CONTAINER_ID", "other")
        forecast_client.headers["X-Container-Id"] = "other"
        await state.apply_config(DeviceConfig.model_validate({**home["config"], "container_id": "other"}))
    fetch = AsyncMock(return_value=successful_result())
    monkeypatch.setattr(state.provider, "fetch", fetch)
    state.registry.get(target)["next_fetch_at"] = NOW.isoformat()
    params = {"different": True} if change == "args" else {}
    conflict = await forecast_client.post("/command", headers=KEY, json={
        "command": "refresh", "config_id": target, "params": params,
    })
    fetch.assert_not_awaited()
    assert conflict.status_code == 409
    assert "original-weather" not in conflict.text


@pytest.mark.anyio
async def test_replacement_while_claiming_key_never_fetches_new_target(forecast_client, monkeypatch):
    store = state.scoped_automations().idempotency_store
    claim = store.claim
    fetch = AsyncMock(return_value=successful_result())

    async def replace(key):
        await state.apply_config(DeviceConfig(id="home", latitude=60, longitude=10, elevation_m=1))
        state.registry.get("home")["next_fetch_at"] = NOW.isoformat()
        monkeypatch.setattr(state.provider, "fetch", fetch)
        return await claim(key)

    monkeypatch.setattr(store, "claim", replace)
    result = await forecast_client.post("/command", json=REFRESH, headers=KEY)
    fetch.assert_not_awaited()
    assert result.status_code == 409


@pytest.mark.anyio
async def test_replacement_during_receipt_lookup_suppresses_old_forecast(forecast_client, monkeypatch):
    assert (await forecast_client.post("/command", json=REFRESH, headers=KEY)).status_code == 200
    store = state.scoped_automations().idempotency_store
    lookup = store.get

    async def replace(key):
        receipt = await lookup(key)
        await state.apply_config(DeviceConfig(id="home", latitude=63, longitude=10, elevation_m=1))
        return receipt

    monkeypatch.setattr(store, "get", replace)
    response = await forecast_client.post("/command", json=REFRESH, headers=KEY)
    assert response.status_code == 409
    assert "hourly_forecast" not in response.text


@pytest.mark.anyio
async def test_removed_refresh_waiting_for_slot_never_calls_provider(forecast_client, monkeypatch):
    entry = state.registry.get("home")
    blocked = asyncio.Semaphore(0)
    monkeypatch.setattr(state, "_refresh_slots", blocked)
    fetch = AsyncMock(return_value=successful_result())
    monkeypatch.setattr(state.provider, "fetch", fetch)
    pending = asyncio.create_task(state.refresh_entry(entry, force_due=True))
    await asyncio.sleep(0)
    assert not pending.done()
    await state.remove_config("home")
    blocked.release()
    with pytest.raises(HTTPException) as obsolete:
        await pending
    assert obsolete.value.status_code == 409
    fetch.assert_not_awaited()


@pytest.mark.anyio
async def test_foreign_live_entry_cannot_use_receipt(forecast_client, monkeypatch):
    assert (await forecast_client.post("/command", json=REFRESH, headers=KEY)).status_code == 200
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "new")
    forecast_client.headers["X-Container-Id"] = "new"
    response = await forecast_client.post("/command", json=REFRESH, headers=KEY)
    assert response.status_code == 403
    assert "hourly_forecast" not in response.text


@pytest.mark.anyio
async def test_unexpected_refresh_failure_isolated_and_marked_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [NOW]
    setup = True
    monkeypatch.setattr(state, "UTC_NOW", lambda: clock[0])
    monkeypatch.setattr(state, "retry_deadline", lambda _headers, now, _failures: now + timedelta(hours=3))

    async def fetch(**kwargs):
        if not setup and kwargs["latitude"] == 59.9139:
            raise RuntimeError("unexpected provider defect")
        return successful_result(clock[0])

    monkeypatch.setattr(state.provider, "fetch", fetch)
    await state.apply_config(DeviceConfig(id="bad", latitude=59.9139, longitude=10.7522, elevation_m=23))
    await state.apply_config(DeviceConfig(id="good", latitude=60.3913, longitude=5.3221, elevation_m=12))
    setup = False
    clock[0] += timedelta(hours=3)
    await state.poll_forecasts_once()

    bad = state._state_for("bad")
    good = state._state_for("good")
    assert bad["connected"] is False
    assert bad["data_stale"] is True
    assert bad["stale_reason"] == "unexpected_refresh_error"
    assert good["connected"] is True
    assert good["data_stale"] is False


@pytest.mark.anyio
async def test_background_task_failure_is_consumed_and_shutdown_cancels_tasks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fail() -> None:
        raise RuntimeError("telemetry defect")

    failed = asyncio.create_task(fail())
    state._background_tasks.add(failed)
    failed.add_done_callback(state._finish_background_task)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert failed not in state._background_tasks
    assert "met_no_background_task_failed" in caplog.text

    pending = asyncio.create_task(asyncio.Event().wait())
    state._background_tasks.add(pending)
    pending.add_done_callback(state._finish_background_task)
    await state.cancel_background_tasks()
    assert pending.cancelled()
    assert not state._background_tasks
