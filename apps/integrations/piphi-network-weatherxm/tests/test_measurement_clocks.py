from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from piphi_network_weatherxm import state, weatherxm
from piphi_network_weatherxm.weatherxm import WeatherXMClient, WeatherXMError, parse_source_timestamp


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def stations(monkeypatch):
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "worker")
    entries = {
        name: {"config_id": name, "device_id": f"sensor-{name}", "station_id": name,
               "alias": name, "container_id": "worker"}
        for name in ("roof", "garden")
    }
    monkeypatch.setattr(state.registry, "entries", entries)
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state, "_clients", {})
    monkeypatch.setattr(state, "append_runtime_event", lambda *args: None)
    return entries


@pytest.mark.parametrize("delta", [1, 999999, 60_000_000, 300_000_000])
def test_no_positive_clock_skew_is_accepted(delta):
    receipt = datetime(2026, 1, 1, tzinfo=UTC)
    assert parse_source_timestamp(receipt.isoformat(), now=receipt) == receipt
    with pytest.raises(WeatherXMError, match="provider_contract"):
        parse_source_timestamp((receipt + timedelta(microseconds=delta)).isoformat(), now=receipt)


@pytest.mark.anyio
async def test_observation_health_and_untimed_quality_have_separate_provenance(
    stations, isolated_delivery, monkeypatch
):
    entry = stations["roof"]
    receipt = datetime(2026, 1, 1, tzinfo=UTC)
    source = receipt - timedelta(minutes=12)
    device = {"id": "roof", "current_weather": {"timestamp": source.isoformat(), "temperature": 0,
              "humidity": 54}, "metrics": {"qod_score": 0, "timestamp": "unknown"}}
    client = WeatherXMClient(api_token="synthetic")
    monkeypatch.setattr(client, "resolve_device", AsyncMock(return_value=device))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return receipt

    monkeypatch.setattr(weatherxm, "datetime", Clock)
    try:
        reading = await state._read_provider(client, entry)
    finally:
        await client.close()
    snapshot = state._publish_success(entry, reading)
    assert snapshot["qod_score"] == 0
    assert snapshot["production_publication_allowed"] is False
    assert snapshot["fetched_at"] == receipt.isoformat()
    weather, health = isolated_delivery
    assert weather["metrics"] == {"temperature_c": 0, "humidity_percent": 54}
    assert weather["units"] == {"temperature_c": "C", "humidity_percent": "%"}
    assert weather["timestamp"] == source.isoformat()
    assert health["metrics"] == {"connected": True, "api_latency_ms": reading.latency_ms}
    assert health["units"] == {"connected": "bool", "api_latency_ms": "ms"}
    assert health["timestamp"] == receipt.isoformat()
    for batch in isolated_delivery:
        assert (batch["config_id"], batch["device_id"], batch["container_id"]) == (
            "roof", "sensor-roof", "worker"
        )


@pytest.mark.anyio
async def test_future_and_equal_time_conflicts_cannot_poison_next_poll_or_sibling(
    stations, isolated_delivery, monkeypatch
):
    base = datetime.now(UTC) - timedelta(minutes=10)
    payloads = {
        name: {"id": name, "current_weather": {"timestamp": base.isoformat(), "temperature": 20},
               "metrics": {"qod_score": 0.7}}
        for name in stations
    }
    client = WeatherXMClient(api_token="synthetic")
    monkeypatch.setattr(client, "resolve_device", AsyncMock(side_effect=payloads.__getitem__))
    state._clients.update(dict.fromkeys(stations, client))
    try:
        await state.refresh_all_entries()
        original = stations["roof"]["last_success_at"]
        isolated_delivery.clear()
        for index in range(1, 129):
            timestamp = datetime.now(UTC) + timedelta(minutes=2) if index % 2 else base
            payloads["roof"]["current_weather"].update(timestamp=timestamp.isoformat(), temperature=99)
            payloads["garden"]["current_weather"].update(
                timestamp=(base + timedelta(seconds=index)).isoformat(), temperature=index
            )
            roof, garden = await state.refresh_all_entries()
            assert roof["stale"] and not roof["available"]
            assert roof["temperature_c"] == 20 and roof["last_success_at"] == original
            assert roof["source_observed_at"] == base.isoformat()
            assert garden["available"] and garden["temperature_c"] == index
        assert len(isolated_delivery) == 256
        assert {batch["config_id"] for batch in isolated_delivery} == {"garden"}
        payloads["roof"]["current_weather"].update(temperature=20, timestamp=base.isoformat())
        payloads["roof"]["metrics"]["qod_score"] = 0.8
        unchanged = await state.refresh_entry(stations["roof"])
        assert unchanged["available"] and unchanged["qod_score"] == 0.8
        payloads["roof"]["current_weather"].update(
            temperature=21, timestamp=(base + timedelta(seconds=1)).isoformat()
        )
        recovered = await state.refresh_entry(stations["roof"])
        assert recovered["available"] and recovered["temperature_c"] == 21
    finally:
        await client.close()
