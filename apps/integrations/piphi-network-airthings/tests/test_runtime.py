from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime

import pytest
import piphi_network_airthings.runtime as runtime

from piphi_network_airthings.cloud.models import (
    MOLD_RISK_METRIC_KEY,
    AirthingsCloudDevice,
    AirthingsLatestSample,
    capabilities_for_device,
)
from piphi_network_airthings.cloud.client import AirthingsCloudRequestError
from piphi_network_airthings.runtime import (
    AirthingsCloudConfig,
    _compute_mold_risk_level,
    _filtered_telemetry_payload,
    _sample_freshness,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("source, poll", [
    ("12:01:00", "13:01:01"),  # newer but stale
    ("11:59:59", "12:01:00"),  # recent but regressed
    ("12:01:01", "12:01:00"),  # future
    ("12:07:00", "12:01:00"),
    ("12:00:00", "12:01:00"),  # conflicting replay
])
async def test_invalid_observation_only_sends_heartbeat(monkeypatch, source, poll):
    deliveries, events = [], []

    def capture(**kwargs):
        deliveries.append((kwargs["timestamp"], kwargs["metrics"]))
        task = asyncio.get_running_loop().create_future()
        task.set_result(True)
        return task

    monkeypatch.setattr(runtime, "schedule_telemetry_delivery", capture)
    monkeypatch.setattr(runtime, "_schedule_runtime_event_delivery", lambda **kw: events.append(kw))
    entry = {"config_id": "mini", "device_ref": "mini", "device_model": "WAVE_MINI",
             "poll_interval_seconds": 360}
    runtime.registry.set("mini", entry)

    def stamp(time):
        return f"2026-11-16T{time}+00:00"

    async def observe(source, poll, temp):
        sample = AirthingsLatestSample(
            serial_number="2950068674", recorded_at=stamp(source),
            metrics={"temperature_c": temp, "humidity_percent": 92.0}, units={},
        )
        runtime._update_state_snapshot(config_id="mini", entry=entry, sample=sample, polled_at=stamp(poll))
        await asyncio.sleep(0)

    await observe("10:59:59", "12:00:00", 30)
    cold = runtime.registry.state_snapshots["mini"]["state"]
    assert cold["stale"] and not cold["available"]
    assert cold.get("sampled_at") is None and cold.get("temperature_c") is None
    assert not entry.get("mold_history")
    assert deliveries == [(stamp("12:00:00"), {"connected": True, "read_failed": False})]
    await observe("12:00:00", "12:00:01", 22)
    history = deepcopy(entry["mold_history"])
    deliveries.clear()
    await observe(source, poll, 30)
    assert deliveries == [(stamp(poll), {"connected": True, "read_failed": False})]
    assert events == []
    assert entry["mold_history"] == history
    state = runtime.registry.state_snapshots["mini"]["state"]
    assert state["stale"] and not state["available"]
    assert state["temperature_c"] == 22
    assert state["source_observed_at"] == state["sampled_at"] == stamp("12:00:00")
    assert state["last_success_at"] == stamp("12:00:01")
    assert state["fetched_at"] == stamp(poll)
    assert runtime.poll_status["mini"]["last_sample_recorded_at"] == stamp("12:00:00")
    await observe(poll, poll, 23)
    assert runtime.registry.state_snapshots["mini"]["state"]["available"]
    assert deliveries[1][1]["temperature_c"] == 23
    assert [event["event_type"] for event in events] == ["device.state_changed"]


def test_filtered_telemetry_payload_drops_none_metrics_and_unmatched_units() -> None:
    metrics, units, dropped_metrics = _filtered_telemetry_payload(
        metrics={
            "radon_short_term_bqm3": 61.0,
            "co2_ppm": None,
            "connected": True,
            "read_failed": False,
            "rssi_dbm": None,
        },
        units={
            "radon_short_term_bqm3": "Bq/m3",
            "co2_ppm": "ppm",
            "rssi_dbm": "dBm",
        },
    )

    assert metrics == {
        "radon_short_term_bqm3": 61.0,
        "connected": True,
        "read_failed": False,
    }
    assert units == {
        "radon_short_term_bqm3": "Bq/m3",
    }
    assert dropped_metrics == ["co2_ppm", "rssi_dbm"]


def test_compute_mold_risk_level_for_wave_mini_uses_rolling_history() -> None:
    entry = {
        "config_id": "cfg-1",
        "serial_number": "2950068674",
        "device_model": "WAVE_MINI",
        "poll_interval_seconds": 360,
    }

    first = AirthingsLatestSample(
        serial_number="2950068674",
        recorded_at="2026-04-17T00:00:00+00:00",
        metrics={"temperature_c": 22.0, "humidity_percent": 92.0},
        units={},
    )
    second = AirthingsLatestSample(
        serial_number="2950068674",
        recorded_at="2026-04-19T00:00:00+00:00",
        metrics={"temperature_c": 22.0, "humidity_percent": 92.0},
        units={},
    )

    assert _compute_mold_risk_level(entry=entry, sample=first) is not None
    risk_level = _compute_mold_risk_level(entry=entry, sample=second)

    assert risk_level is not None
    assert 1 <= risk_level <= 10


def test_capabilities_for_wave_mini_include_mold_risk() -> None:
    sample = AirthingsLatestSample(
        serial_number="2950068674",
        recorded_at="2026-04-19T00:00:00+00:00",
        metrics={MOLD_RISK_METRIC_KEY: 4},
        units={},
    )

    capabilities = capabilities_for_device(
        device=AirthingsCloudDevice(
            serial_number="2950068674",
            name="Mini",
            device_type="WAVE_MINI",
            sensors=[],
        ),
        sample=sample,
    )

    assert MOLD_RISK_METRIC_KEY in capabilities


def test_sample_rejects_nonfinite_and_out_of_range_metrics_without_raw_payload() -> None:
    sample = AirthingsLatestSample.from_api_payload(
        "2930046980",
        {
            "data": {
                "recorded": "2026-09-29T12:00:00+00:00",
                "temp": "NaN",
                "humidity": 101,
                "co2": 850,
                "battery": -1,
                "privateUpstreamField": "must-not-leak",
            }
        },
    )

    assert sample.metrics["temperature_c"] is None
    assert sample.metrics["humidity_percent"] is None
    assert sample.metrics["co2_ppm"] == 850.0
    assert sample.metrics["battery_percent"] is None
    assert sample.state_payload()["metadata"] == {"source": "airthings_consumer_cloud"}
    assert "privateUpstreamField" not in str(sample.state_payload())


def test_sample_rejects_overflowing_numbers_and_invalid_measurement_time() -> None:
    import pytest

    with pytest.raises(ValueError, match="timestamp"):
        AirthingsLatestSample.from_api_payload(
            "2930046980",
            {
                "data": {
                    "recorded": 10**10000,
                    "co2": 10**10000,
                    "battery": "1e999",
                    "rssi": "-1e999",
                }
            },
        )


def test_config_enforces_home_assistant_six_minute_poll_floor() -> None:
    import pytest

    with pytest.raises(ValueError):
        AirthingsCloudConfig.model_validate(
            {
                "id": "cfg",
                "client_id": "client",
                "client_secret": "secret",
                "account_id": "account",
                "device_ref": "device-ref",
                "poll_interval_seconds": 359,
            }
        )


def test_sample_freshness_marks_old_data_stale_and_rejects_future_data() -> None:
    stale, age = _sample_freshness(
        "2026-11-16T10:00:00+00:00",
        "2026-11-16T12:00:01+00:00",
    )
    assert stale is True
    assert age == 7201

    import pytest

    with pytest.raises(AirthingsCloudRequestError, match="future"):
        _sample_freshness(
            "2026-11-16T12:06:00+00:00",
            "2026-11-16T12:00:00+00:00",
        )
