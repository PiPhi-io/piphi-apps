from __future__ import annotations

import json

from pydantic import ValidationError
import pytest

from piphi_network_nut.schemas import DeviceConfig
from piphi_network_nut.security import redact


def test_credentials_require_verified_tls_policy() -> None:
    with pytest.raises(ValidationError):
        DeviceConfig(id="nut", host="upsd.lan", username="reader", password="secret", tls_policy="preferred")
    with pytest.raises(ValidationError):
        DeviceConfig(id="nut", host="upsd.lan", username="reader")
    with pytest.raises(ValidationError):
        DeviceConfig(id="nut", host="upsd.lan", username="reader\nSET", password="secret")


@pytest.mark.parametrize(
    "values",
    [
        {"tls_policy": "disabled", "custom_ca_path": "/certs/ca.pem"},
        {"tls_policy": "preferred", "custom_ca_path": "/certs/ca.pem"},
        {"tls_policy": "preferred", "username": "reader", "password": "secret"},
        {"tls_policy": "disabled", "username": "reader", "password": "secret"},
    ],
)
def test_tls_custom_ca_and_auth_configuration_matrix_rejects_unsafe_combinations(values) -> None:
    with pytest.raises(ValidationError):
        DeviceConfig(id="nut", host="upsd.lan", **values)


def test_tls_custom_ca_and_hostname_configuration_matrix_accepts_safe_combinations() -> None:
    assert DeviceConfig(id="nut", host="UPSD.LAN.").host == "upsd.lan"
    assert DeviceConfig(id="nut", host="upsd.lan", custom_ca_path="/certs/ca.pem").tls_policy == "required"
    assert DeviceConfig(id="nut", host="upsd.lan", username="reader", password="secret").tls_policy == "required"


def test_secret_redaction_is_recursive_and_serializable() -> None:
    value = redact({"username": "reader", "password": "secret", "nested": ["password=secret", {"token": "abc"}], "host": "upsd.lan"})
    rendered = json.dumps(value)
    assert "secret" not in rendered and "reader" not in rendered and "abc" not in rendered
    assert value["host"] == "upsd.lan"
