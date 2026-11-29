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


def test_secret_redaction_is_recursive_and_serializable() -> None:
    value = redact({"username": "reader", "password": "secret", "nested": ["password=secret", {"token": "abc"}], "host": "upsd.lan"})
    rendered = json.dumps(value)
    assert "secret" not in rendered and "reader" not in rendered and "abc" not in rendered
    assert value["host"] == "upsd.lan"
