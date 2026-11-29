from __future__ import annotations

import math

from hypothesis import given, strategies as st

from piphi_network_nut.normalization import normalize_variables, stable_server_id, stable_ups_id


def test_missing_null_vendor_and_malformed_values_are_bounded() -> None:
    state, units, cleaned = normalize_variables({
        "ups.status": "OL OQ", "battery.charge": "NaN", "battery.runtime": "(null)",
        "ups.alarm": "UTILITY_FAIL", "vendor.magic": "opaque-value",
    })
    assert state["online"] is True
    assert state["status_unknown"] == ["OQ"]
    assert "battery_charge_percent" not in state
    assert state["malformed_variables"] == {"battery.charge": "invalid_numeric"}
    assert "battery.runtime" not in cleaned
    assert state["vendor_opaque"] == {"vendor.magic": "opaque-value"}
    assert units == {}


@given(st.floats(allow_nan=False, allow_infinity=False, width=32))
def test_numeric_normalization_never_changes_finite_values(value: float) -> None:
    state, _, _ = normalize_variables({"battery.charge": str(value)})
    assert math.isclose(state["battery_charge_percent"], value, rel_tol=1e-6, abs_tol=1e-6)


@given(st.text(alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")), min_size=1, max_size=32))
def test_stable_ids_are_deterministic_and_opaque(ups_name: str) -> None:
    server = stable_server_id("upsd.lan", 3493)
    assert stable_ups_id(server, ups_name) == stable_ups_id(server, ups_name)
    assert stable_ups_id(server, ups_name).startswith("nut-ups-")
    assert len(stable_ups_id(server, ups_name)) == len("nut-ups-") + 20
