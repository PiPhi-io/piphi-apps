from datetime import UTC, datetime, timedelta
from pathlib import Path
import runpy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from piphi_network_sense import state
from piphi_network_sense.extended_api import SenseExtendedApi
from piphi_network_sense.schemas import DeviceConfig
from piphi_network_sense.sense_client import SenseAuthenticationError, SenseEnergyClient, SenseTransientError
from piphi_network_sense.service import SenseRuntimeService


def test_environment_cannot_select_fixture(monkeypatch):
    monkeypatch.setenv("PIPHI_SENSE_FAKE_ACCOUNT", "release-qualification-v1")
    assert isinstance(state.sense_service.client_factory(), SenseEnergyClient)


def test_qualification_injects_client_only_in_test_launcher(monkeypatch):
    from piphi_network_sense import main

    installed = []
    monkeypatch.setattr(state.sense_service, "client_factory", SenseEnergyClient)
    monkeypatch.setattr(main, "main", lambda: installed.append(state.sense_service.client_factory()))
    runpy.run_path(str(Path(__file__).with_name("qualification_account.py")), run_name="__main__")
    assert installed[0].monitor_id == "qualification-monitor-01"


@pytest.fixture
async def monitor(monkeypatch):
    provider = SimpleNamespace(
        update_realtime=AsyncMock(), get_trend_data=AsyncMock(), _monitor=True,
        time_zone="UTC", active_power=81, active_solar_power=None,
        active_voltage=[], active_frequency=None, daily_usage=7,
        daily_production=None, daily_from_grid=None, daily_to_grid=None,
        devices=[SimpleNamespace(id="a", name="A", icon="", power_w=None,
                                 is_on=False, energy_kwh={})],
    )
    client = SenseEnergyClient()
    client.authenticate = AsyncMock()
    client.monitor_id = "m"
    client._sense = provider
    client._scale = SimpleNamespace(DAY="day")
    snapshots = {}
    deliveries = []
    monkeypatch.setattr("piphi_network_sense.service.schedule_telemetry_delivery",
                        lambda **kw: deliveries.append(kw["metrics"]))
    service = SenseRuntimeService(
        registry=SimpleNamespace(state_snapshots=snapshots, update_state=lambda key, value, **kw:
                                 snapshots.update({key: {"state": value}})),
        runtime=SimpleNamespace(process_state=None, auth=None), telemetry=None,
        client_factory=lambda: client,
    )
    try:
        await service.configure(DeviceConfig(id="c", email="a@example.invalid", password="test",
                                             expose_appliance_activity=True),
                                {"config_id": "c"})
        yield service, provider, snapshots, deliveries
    finally:
        await service.close()


@pytest.mark.anyio
async def test_delayed_reads_keep_each_successful_observation_time(monitor, monkeypatch):
    service, provider, _, _ = monitor
    start = datetime(2026, 5, 1, 23, 59, 40, tzinfo=UTC)
    clock = SimpleNamespace(seconds=0)

    def at(seconds):
        return start + timedelta(seconds=seconds)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return at(clock.seconds)

    for module in ("service", "sense_client", "extended_api"):
        monkeypatch.setattr(f"piphi_network_sense.{module}.datetime", Clock, raising=False)
    calls = []
    monkeypatch.setattr("piphi_network_sense.service.schedule_telemetry_delivery",
                        lambda **kwargs: calls.append(kwargs))

    async def realtime():
        clock.seconds = 2
        provider.active_solar_power = 0
        provider.devices[0].power_w = 31

    async def trends(scale):
        clock.seconds = 10
        provider.devices[0].energy_kwh = {scale: 1.5}
        provider.devices[0].power_w = 99
        provider.active_solar_power = 99

    async def private(endpoint, payload):
        clock.seconds += 40
        provider.daily_usage = 99
        provider.devices[0].energy_kwh["day"] = 99
        return {"devices": [], "always_on": 0, "unknown": 6,
                "timeline": {"items": []}}[endpoint.rsplit("/", 1)[-1]]

    provider.update_realtime = realtime
    provider.get_trend_data = trends
    client = service.client_factory()
    client._extended_enabled = True
    client._extended = SenseExtendedApi(private, monitor_id="m", user_id="u")
    result = await service.refresh(force_trends=True)
    samples = {}
    for call in calls:
        assert call["config_id"] == "c" and call["metrics"]
        for key, value in call["metrics"].items():
            assert key not in samples
            samples[key] = (call["device_id"], value, call.get("timestamp"))
    assert samples["active_power_w"] == ("m", 81, at(2).isoformat())
    assert samples["active_solar_power_w"] == ("m", 0, at(2).isoformat())
    assert samples["device_power_w"] == ("a", 31, at(2).isoformat())
    assert samples["device_on"] == ("a", False, at(2).isoformat())
    assert samples["daily_usage_kwh"] == ("m", 7, at(10).isoformat())
    assert samples["device_daily_energy_kwh"] == ("a", 1.5, at(10).isoformat())
    assert samples["always_on_power_w"] == ("m", 0, at(90).isoformat())
    assert samples["other_power_w"] == ("m", 6, at(130).isoformat())
    assert result["last_success_at"] == at(2).isoformat()
    assert result["freshness"]["realtime"]["age_seconds"] == 168
    assert result["freshness"]["daily_trends"]["observed_at"] == at(10).isoformat()
    assert result["freshness"]["daily_trends"]["stale"]
    assert result["periods"]["daily"]["start"].startswith("2026-05-01")


@pytest.mark.anyio
@pytest.mark.parametrize("jump", [10, -1])
async def test_cached_daily_window_uses_original_provider_day(monitor, monkeypatch, jump):
    service, provider, _, deliveries = monitor
    # New York midnight is 05:00 UTC in January. Neither jump crosses UTC midnight.
    start = datetime(2026, 1, 2, 4, 59, 50, tzinfo=UTC)
    clock = SimpleNamespace(now=start)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.now

    for module in ("service", "sense_client"):
        monkeypatch.setattr(f"piphi_network_sense.{module}.datetime", Clock)
    provider.time_zone = "America/New_York"
    provider.devices[0].energy_kwh = {"day": 2}
    initial = await service.refresh(force_trends=True)
    assert not initial["freshness"]["daily_trends"]["stale"]
    assert initial["periods"]["daily"]["start"].startswith("2026-01-01")
    deliveries.clear()
    provider.time_zone = "UTC"
    if jump > 0:
        clock.now = start + timedelta(seconds=jump - 1)
        before_midnight = await service.refresh()
        assert not before_midnight["freshness"]["daily_trends"]["stale"]
    for seconds in (jump, 1):
        clock.now = start + timedelta(seconds=seconds)
        current = await service.refresh()
        daily = current["freshness"]["daily_trends"]
        assert daily["stale"] and daily["observed_at"] == start.isoformat()
        assert not current["freshness"]["realtime"]["stale"]
        assert current["periods"] == initial["periods"]
        assert current["daily_usage_kwh"] == 7
        assert current["devices"][0]["daily_energy_kwh"] == 2
        assert not any("daily" in key for batch in deliveries for key in batch)
    clock.now = start + timedelta(seconds=20)
    recovered = await service.refresh(force_trends=True)
    assert not recovered["freshness"]["daily_trends"]["stale"]
    assert recovered["periods"]["daily"]["start"].startswith("2026-01-02")


@pytest.mark.anyio
@pytest.mark.parametrize("missing", [None, "", False, float("nan"), float("inf")])
async def test_bad_realtime_keeps_last_good_without_telemetry(monitor, missing):
    service, provider, snapshots, deliveries = monitor
    before = snapshots["c"]["state"]
    deliveries.clear()
    provider.active_power = missing
    with pytest.raises(SenseTransientError):
        await service.refresh()
    failed = snapshots["c"]["state"]
    assert failed["active_power_w"] == 81
    assert failed["last_success_at"] == before["last_success_at"]
    assert failed["freshness"]["realtime"]["stale"]
    assert not deliveries


@pytest.mark.anyio
async def test_missing_trends_survive_realtime_only_until_valid_zero(monitor):
    service, provider, snapshots, deliveries = monitor
    before = snapshots["c"]["state"]
    provider.daily_usage = None
    provider.active_power = 0
    for forced in (True, False):
        deliveries.clear()
        current = await service.refresh(force_trends=forced)
        assert current["daily_usage_kwh"] == 7
        trends = current["freshness"]["daily_trends"]
        assert trends["stale"]
        assert trends["observed_at"] == before["freshness"]["daily_trends"]["observed_at"]
        assert deliveries[0]["active_power_w"] == 0
        assert "daily_usage_kwh" not in deliveries[0]
    provider.daily_usage = 0
    current = await service.refresh(force_trends=True)
    assert not current["freshness"]["daily_trends"]["stale"]
    assert deliveries[-2]["daily_usage_kwh"] == 0


@pytest.mark.anyio
async def test_optional_metrics_and_skipped_trends_are_not_synthetic_samples(monitor):
    service, provider, _, deliveries = monitor
    assert not {"active_solar_power_w", "frequency_hz", "daily_production_kwh"} & deliveries[0].keys()
    assert deliveries[-1] == {"device_on": False}
    provider.devices[0].power_w = 0
    provider.devices[0].energy_kwh = {"day": 0}
    await service.refresh(force_trends=True)
    assert deliveries[-1]["device_daily_energy_kwh"] == 0
    current = await service.refresh()
    assert current["daily_usage_kwh"] == 7
    assert "daily_usage_kwh" not in deliveries[-2]
    assert deliveries[-1] == {"device_on": False, "device_power_w": 0}


@pytest.mark.anyio
async def test_no_first_trend_or_device_inventory_is_unknown(monitor):
    service, provider, snapshots, deliveries = monitor
    await service.close()
    provider.daily_usage = None
    provider.devices = None
    client = service.client_factory()
    client._sense = provider
    deliveries.clear()
    await service.configure(DeviceConfig(id="new", email="a@example.invalid", password="test",
                                         expose_appliance_activity=True), {"config_id": "new"})
    current = snapshots["new"]["state"]
    assert current["freshness"]["daily_trends"]["observed_at"] is None
    assert current["freshness"]["daily_trends"]["stale"]
    assert current["daily_usage_kwh"] is None
    assert "active_device_count" not in deliveries[0]


@pytest.mark.anyio
async def test_lost_auth_prevents_next_provider_read(monitor, monkeypatch):
    from fastapi import HTTPException

    service, provider, snapshots, deliveries = monitor
    service.require_auth = state.require_runtime_auth
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    deliveries.clear()
    provider.update_realtime.reset_mock()
    with pytest.raises(HTTPException, match="503"):
        await service.refresh()
    provider.update_realtime.assert_not_awaited()
    assert snapshots["c"]["state"]["stale"]
    assert not deliveries


@pytest.mark.anyio
async def test_trend_exception_does_not_discard_realtime_or_resend_cached_totals(monitor):
    service, provider, snapshots, deliveries = monitor
    previous = snapshots["c"]["state"]
    provider.active_power = 0
    provider.get_trend_data.side_effect = TimeoutError("private detail")
    provider.devices[0].energy_kwh = {"day": 9}
    deliveries.clear()
    current = await service.refresh(force_trends=True)
    assert current["available"] and not current["freshness"]["realtime"]["stale"]
    assert deliveries[0]["active_power_w"] == 0
    assert current["daily_usage_kwh"] == 7
    assert current["freshness"]["daily_trends"]["stale"]
    assert current["freshness"]["daily_trends"]["observed_at"] == (
        previous["freshness"]["daily_trends"]["observed_at"]
    )
    assert "daily_usage_kwh" not in deliveries[0]
    assert "device_daily_energy_kwh" not in deliveries[1]
    assert "private detail" not in str(current)


@pytest.mark.anyio
async def test_trend_auth_failure_keeps_realtime_but_blocks_further_acquisition(monitor):
    service, provider, _, deliveries = monitor
    provider.get_trend_data.side_effect = SenseAuthenticationError("private detail")
    result = await service.refresh(force_trends=True)
    assert deliveries[-2]["active_power_w"] == 81
    assert result["reauth_required"] and result["retry"]["blocked_until_reconfigure"]
    provider.update_realtime.reset_mock()
    with pytest.raises(SenseAuthenticationError):
        await service.refresh()
    provider.update_realtime.assert_not_awaited()


@pytest.mark.anyio
async def test_extended_freshness_tracks_observations_instead_of_poll_attempts(monitor):
    service, _, snapshots, deliveries = monitor
    assert snapshots["c"]["state"]["freshness"]["private_activity"]["observed_at"] is None
    responses = {"devices": [], "timeline": {"items": []}, "always_on": 12, "unknown": 6}

    async def api_call(endpoint, payload):
        return responses[endpoint.rsplit("/", 1)[-1]]

    client = service.client_factory()
    client._extended_enabled = True
    client._extended = SenseExtendedApi(api_call, monitor_id="m", user_id="u")
    good = await service.refresh(force_trends=True)
    observed = good["freshness"]["private_activity"]["observed_at"]
    assert observed and any(batch.get("always_on_power_w") == 12 for batch in deliveries)
    del responses["always_on"]
    responses["unknown"] = {}
    for forced in (True, False):
        deliveries.clear()
        result = await service.refresh(force_trends=forced)
        assert result["always_on_power_w"] == 12 and result["other_power_w"] == 6
        assert all(not {"always_on_power_w", "other_power_w"} & batch.keys() for batch in deliveries)
        private = result["freshness"]["private_activity"]
        assert private["stale"] and private["observed_at"] == observed
    responses["unknown"] = 0
    deliveries.clear()
    partial = await service.refresh(force_trends=True)
    assert any(batch.get("other_power_w") == 0 for batch in deliveries)
    assert all("always_on_power_w" not in batch for batch in deliveries)
    assert partial["freshness"]["private_activity"]["stale"]
    responses["always_on"] = 12
    recovered = await service.refresh(force_trends=True)
    assert not recovered["freshness"]["private_activity"]["stale"]
    assert any(batch.get("always_on_power_w") == 12 for batch in deliveries)
