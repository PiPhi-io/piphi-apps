from __future__ import annotations

import json
from hypothesis import given, strategies as st

from solar_edge.security import redact
from solar_edge.service import stable_device_id
from solar_edge.statistics import counter_delta


@given(st.dictionaries(st.text(min_size=1, max_size=20), st.text(max_size=50), max_size=20))
def test_redaction_never_changes_non_secret_fields_or_exposes_secret_values(values) -> None:
    payload = {**values, "access_token": "access-canary", "refresh_token": "refresh-canary", "client_secret": "client-canary"}
    result = redact(payload)
    assert result["access_token"] == result["refresh_token"] == result["client_secret"] == "[redacted]"
    assert "access-canary" not in json.dumps(result)
    for key, value in values.items():
        if key.lower() not in {"access_token", "refresh_token", "client_secret", "authorization", "code", "state"}:
            assert result[key] == value


@given(
    site_id=st.integers(min_value=1, max_value=2**31 - 1),
    device_type=st.text(min_size=1, max_size=30),
    serial=st.text(min_size=1, max_size=100),
)
def test_device_identity_is_stable_namespaced_and_input_sensitive(site_id, device_type, serial) -> None:
    identity = stable_device_id(site_id, device_type, serial)
    assert identity == stable_device_id(site_id, device_type, serial)
    assert identity != stable_device_id(site_id + 1, device_type, serial)


@given(st.lists(st.floats(min_value=0, max_value=1e12, allow_nan=False, allow_infinity=False), min_size=2, max_size=100))
def test_counter_deltas_never_turn_resets_into_negative_statistics(samples) -> None:
    deltas = [counter_delta(previous, current)[0] for previous, current in zip(samples, samples[1:])]
    assert all(delta >= 0 for delta in deltas)
