import pytest

from com_piphi_await_element.lib.awair_client import AwairTransportError, normalize_payload


DEVICE_TIME = "2026-05-13T16:55:28.665+02:00"


@pytest.mark.parametrize("humidity", [0, 47.5, 100])
def test_humidity_alone_preserves_device_time_without_inventing_temperature(humidity):
    assert normalize_payload({"timestamp": DEVICE_TIME, "humid": humidity}) == {
        "timestamp": DEVICE_TIME,
        "humidity": humidity,
    }


@pytest.mark.parametrize("humidity", [-0.1, 100.1, False, None, "48", float("nan"), float("inf")])
def test_invalid_humidity_rejected_even_with_another_primary_measurement(humidity):
    with pytest.raises(AwairTransportError, match="invalid_response"):
        normalize_payload({"timestamp": DEVICE_TIME, "humid": humidity, "co2": 654})


def test_derived_measurements_do_not_qualify_as_relative_humidity():
    with pytest.raises(AwairTransportError, match="invalid_response"):
        normalize_payload({"timestamp": DEVICE_TIME, "abs_humid": 12, "dew_point": 14})
