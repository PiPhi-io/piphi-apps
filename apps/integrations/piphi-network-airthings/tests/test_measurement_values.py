import asyncio
from types import SimpleNamespace

import pytest

import piphi_network_airthings.runtime as runtime
from piphi_network_airthings.cloud.models import AirthingsLatestSample


OBSERVED_AT = "2026-11-16T11:59:00+00:00"


def _wire_sample(shape, *, temperature, battery, rssi):
    if shape == "sensor-list":
        return {
            "recorded": OBSERVED_AT,
            "sensors": [
                {"sensorType": "temp", "value": temperature},
                {"sensorType": "rssi", "value": rssi},
            ],
            "batteryPercentage": battery,
        }
    return {
        "data": {"recorded": OBSERVED_AT, "temp": temperature, "battery": battery, "rssi": rssi},
    }


@pytest.mark.parametrize("shape", ["sensor-list", "data"])
@pytest.mark.parametrize(
    "value, expected",
    [
        pytest.param(False, (None, None, None), id="false"),
        pytest.param(True, (None, None, None), id="true"),
        pytest.param(0, (0.0, 0, 0), id="numeric-zero"),
        pytest.param("0", (0.0, 0, 0), id="string-zero"),
        pytest.param("19", (19.0, 19, None), id="numeric-string"),
    ],
)
def test_wire_measurements_reject_booleans_without_losing_numeric_values(shape, value, expected):
    payload = _wire_sample(shape, temperature=value, battery=value, rssi=value)
    sample = AirthingsLatestSample.from_api_payload("fixture-serial", payload)
    assert (
        sample.metrics["temperature_c"], sample.metrics["battery_percent"], sample.metrics["rssi_dbm"],
    ) == expected


@pytest.mark.parametrize(
    "battery_fields, expected",
    [
        ({"batteryPercentage": 0}, 0),
        ({"batteryPercentage": 0, "battery": 50}, 0),
        ({"batteryPercentage": "0", "battery": 50}, 0),
        ({"batteryPercentage": None, "battery": "50"}, 50),
        ({"battery": 0}, 0),
        ({"batteryPercentage": False, "battery": 50}, 50),
        ({"batteryPercentage": True, "battery": 0}, 0),
        ({"batteryPercentage": -0.5, "battery": 50}, 50),
        ({"batteryPercentage": "100.5", "battery": 52}, 52),
        ({"batteryPercentage": 101, "battery": "52"}, 52),
        ({"batteryPercentage": "unavailable", "battery": 25}, 25),
        ({"batteryPercentage": True, "battery": False}, None),
    ],
)
def test_sensor_list_battery_prefers_a_valid_primary_reading(battery_fields, expected):
    sample = AirthingsLatestSample.from_api_payload(
        "fixture-serial", {"recorded": OBSERVED_AT, "sensors": [], **battery_fields},
    )
    assert sample.metrics["battery_percent"] == expected


@pytest.mark.parametrize("shape", ["sensor-list", "data"])
@pytest.mark.parametrize(
    "battery, rssi, expected",
    [
        pytest.param(-0.5, -200.5, (None, None), id="below-range"),
        pytest.param("100.5", "0.5", (None, None), id="above-range"),
        pytest.param(0.5, -199.5, (0, -199), id="in-range-lower"),
        pytest.param("99.5", "-0.5", (99, 0), id="in-range-upper"),
    ],
)
def test_fractional_integral_metrics_are_range_checked_before_truncation(shape, battery, rssi, expected):
    payload = _wire_sample(shape, temperature=None, battery=battery, rssi=rssi)
    sample = AirthingsLatestSample.from_api_payload("fixture-serial", payload)
    assert (sample.metrics["battery_percent"], sample.metrics["rssi_dbm"]) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["sensor-list", "data"])
async def test_boolean_only_readings_cannot_publish_and_numeric_zero_can(
    async_client, fake_cloud_client, monkeypatch, shape,
):
    config_id, serial = "cfg-wire-values", "fixture-serial"
    config = {
        "id": config_id,
        "container_id": "container-1",
        "client_id": "fixture-client",
        "client_secret": "fixture-placeholder",
        "account_id": "fixture-account",
        "serial_number": serial,
    }
    fake_cloud_client.devices[serial] = {
        "serialNumber": serial, "name": "Fixture", "type": "WAVE_MINI", "sensors": ["temp"],
    }
    deliveries = []

    async def send_metrics(*, timestamp, metrics, **kwargs):
        deliveries.append((timestamp, metrics))

    async def send_event(**kwargs):
        return True

    async def drain_deliveries():
        poller = runtime.poll_tasks[config_id]
        tasks = runtime.runtime.process_state.background_tasks
        await asyncio.gather(*(task for task in tasks if task is not poller))

    polled_at = "2026-11-16T12:00:00+00:00"
    monkeypatch.setattr(runtime, "_utc_now_iso", lambda: polled_at)
    monkeypatch.setattr(runtime, "telemetry_client", SimpleNamespace(send_metrics=send_metrics))
    monkeypatch.setattr(runtime, "event_client", SimpleNamespace(send_event=send_event))
    fake_cloud_client.samples[serial] = _wire_sample(shape, temperature=False, battery=True, rssi=False)
    assert (await async_client.post("/config", json=config)).status_code == 200
    await drain_deliveries()
    state = (await async_client.get("/state")).json()["entries"][config_id]["latest_state"]
    assert state["available"] is False and state.get("sampled_at") is None
    assert deliveries == [(polled_at, {"connected": True, "read_failed": False})]

    numeric = _wire_sample(shape, temperature="0", battery=0, rssi=False)
    if shape == "sensor-list":
        numeric["battery"] = 50
    fake_cloud_client.samples[serial] = numeric
    command = {"command": "refresh", "entity_id": f"device:{config_id}"}
    response = await async_client.post("/command", json=command)
    assert response.status_code == 200
    state = response.json()["state"]
    assert state["available"] is True and state["source_observed_at"] == OBSERVED_AT
    assert state["temperature_c"] == 0 and state["battery_percent"] == 0
    assert state.get("rssi_dbm") is None
    await drain_deliveries()
    assert [delivery for delivery in deliveries if delivery[0] == OBSERVED_AT] == [
        (OBSERVED_AT, {"temperature_c": 0, "battery_percent": 0}),
    ]
