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


def test_non_finite_unit_bearing_and_malformed_numeric_values_are_omitted() -> None:
    state, units, _ = normalize_variables({
        "battery.charge": "Infinity",
        "battery.runtime": "-inf",
        "ups.load": "NaN",
        "input.voltage": "120 V",
        "output.voltage": "12,4",
    })
    assert not ({"battery_charge_percent", "battery_runtime_seconds", "load_percent", "input_voltage_v", "output_voltage_v"} & state.keys())
    assert units == {}
    assert state["malformed_variables"] == {
        "battery.charge": "invalid_numeric",
        "battery.runtime": "invalid_numeric",
        "ups.load": "invalid_numeric",
        "input.voltage": "invalid_numeric",
        "output.voltage": "invalid_numeric",
    }


def test_physically_invalid_numeric_ranges_are_omitted_without_clamping() -> None:
    state, units, _ = normalize_variables({
        "battery.charge": "101",
        "battery.runtime": "-1",
        "ups.load": "-0.1",
        "input.voltage": "-120",
        "output.voltage": "230",
    })
    assert state["output_voltage_v"] == 230
    assert units == {"output_voltage_v": "V"}
    assert state["malformed_variables"] == {
        "battery.charge": "out_of_range",
        "battery.runtime": "out_of_range",
        "ups.load": "out_of_range",
        "input.voltage": "out_of_range",
    }


@given(st.floats(min_value=0, max_value=100, allow_nan=False, allow_infinity=False, width=32))
def test_numeric_normalization_never_changes_finite_values(value: float) -> None:
    state, _, _ = normalize_variables({"battery.charge": str(value)})
    assert math.isclose(state["battery_charge_percent"], value, rel_tol=1e-6, abs_tol=1e-6)


@given(st.text(alphabet=st.characters(whitelist_categories=("Lu", "Ll", "Nd")), min_size=1, max_size=32))
def test_stable_ids_are_deterministic_and_opaque(ups_name: str) -> None:
    server = stable_server_id("upsd.lan", 3493)
    assert stable_ups_id(server, ups_name) == stable_ups_id(server, ups_name)
    assert stable_ups_id(server, ups_name).startswith("nut-ups-")
    assert len(stable_ups_id(server, ups_name)) == len("nut-ups-") + 20
