from __future__ import annotations

import json
import os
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
    monkeypatch.setenv("PIPHI_MET_NO_STATE_PATH", str(tmp_path / "private" / "runtime.json"))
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


@pytest.mark.skipif(os.name != "nt", reason="Windows private default cache directory")
def test_windows_default_store_does_not_adopt_legacy_state(tmp_path, monkeypatch):
    monkeypatch.delenv("PIPHI_MET_NO_STATE_PATH")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    store = state._store()
    store.save({"private": True})
    assert store.load()["entries"] == {"private": True}
    legacy = tmp_path / "data" / "met-no-runtime.json"
    legacy.write_text('{"entries":{"legacy":true}}')
    with pytest.raises(PermissionError, match="legacy"):
        state._store()
    assert legacy.read_text() == '{"entries":{"legacy":true}}'


@pytest.mark.anyio
@pytest.mark.parametrize("stale", [False, True])
@pytest.mark.parametrize("timezone", ["Europe/Oslo", "America/New_York"])
async def test_config_replay_reuses_location_until_fetch_deadline(
    monkeypatch: pytest.MonkeyPatch, stale: bool, timezone: str,
) -> None:
    monkeypatch.setattr(state, "UTC_NOW", lambda: NOW)
    calls = []

    async def fetch(**kwargs):
        calls.append(kwargs)
        return successful_result()

    monkeypatch.setattr(state.provider, "fetch", fetch)
    original = DeviceConfig(id="home", latitude=59.9139, longitude=10.7522, elevation_m=23, timezone="Europe/Oslo")
    await state.apply_config(original)
    entry = state.registry.get("home")
    previous = state._state_for("home")
    if stale:
        previous.update(connected=False, data_stale=True, stale_reason="rate_limited")
        state.registry.update_state("home", previous, device_id=entry["device_id"])
        entry["failures"] = 2
        entry["next_fetch_at"] = (NOW + timedelta(hours=6)).isoformat()
    deadline = entry["next_fetch_at"]
    replacement = original.model_copy(update={"alias": "Updated label", "timezone": timezone})

    await state.apply_config(original)
    await state.apply_config(replacement)

    assert len(calls) == 1
    updated = state.registry.get("home")
    assert updated["config"]["alias"] == "Updated label"
    assert updated["next_fetch_at"] == deadline
    assert updated["failures"] == (2 if stale else 0)
    snapshot = state._state_for("home")
    assert snapshot["fetched_at"] == previous["fetched_at"]
    assert snapshot["data_stale"] is stale
    assert snapshot["connected"] is not stale
    if stale:
        assert snapshot["stale_reason"] == "rate_limited"
    normalized = state.normalize(PAYLOAD, timezone, NOW)
    assert snapshot["daily_forecast"] == normalized["daily_forecast"]
    monkeypatch.setattr(state, "UTC_NOW", lambda: datetime.fromisoformat(deadline))
    await state.apply_config(replacement)
    assert len(calls) == 2
    assert state._state_for("home")["data_stale"] is False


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
    assert await refresh == {}
    assert state.registry.get("home") is None
    assert json.loads(Path(os.environ["PIPHI_MET_NO_STATE_PATH"]).read_text())["entries"] == {}


@pytest.mark.anyio
async def test_inflight_refresh_cannot_overwrite_reconfigured_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [NOW]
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
    await refresh
    assert state.registry.get("home") is replacement
    assert replacement["location_id"] == location_id(60.3913, 5.3221, 12)
    persisted = json.loads(Path(os.environ["PIPHI_MET_NO_STATE_PATH"]).read_text())
    assert persisted["entries"]["home"]["config"]["latitude"] == 60.3913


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
