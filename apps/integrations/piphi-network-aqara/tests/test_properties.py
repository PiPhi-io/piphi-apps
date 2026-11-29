from __future__ import annotations

import json

from hypothesis import given, strategies as st

from piphi_network_aqara.runtime import _bounded_dynamic_value, stable_entity_id
from piphi_network_aqara.security import REDACTED, redact_recursive


@given(st.recursive(st.text(max_size=20), lambda children: st.lists(children, max_size=5) | st.dictionaries(st.text(min_size=1, max_size=20), children, max_size=5), max_leaves=20))
def test_recursive_secret_redaction_never_exposes_canary(payload) -> None:
    wrapped = {"payload": payload, "nested": [{"access_token": "access-canary"}, {"refresh-token": "refresh-canary"}]}
    result = redact_recursive(wrapped, secret_values={"access-canary", "refresh-canary"})
    rendered = json.dumps(result)
    assert "access-canary" not in rendered
    assert "refresh-canary" not in rendered
    assert result["nested"][0]["access_token"] == REDACTED


@given(region=st.sampled_from(["cn", "us", "eu", "kr", "ru", "sg"]), open_id=st.text(min_size=1, max_size=100), did=st.text(min_size=1, max_size=100))
def test_stable_identity_is_deterministic_for_supported_regions(region, open_id, did) -> None:
    assert stable_entity_id(region=region, open_id=open_id, did=did) == stable_entity_id(region=region, open_id=open_id, did=did)


@given(st.floats(allow_nan=True, allow_infinity=True, width=64))
def test_bounded_control_validation_never_accepts_outside_contract(value) -> None:
    binding = {"min_value": 0, "max_value": 100, "whole_number": False}
    if not (value == value and value not in {float("inf"), float("-inf")} and 0 <= value <= 100):
        try:
            _bounded_dynamic_value(value, binding=binding, command="test")
        except Exception:
            return
        raise AssertionError(f"unsafe value accepted: {value!r}")
