from __future__ import annotations

import math
from hashlib import sha256
from typing import Any

NUMERIC_VARIABLES = {
    "battery.charge": ("battery_charge_percent", "%"),
    "battery.runtime": ("battery_runtime_seconds", "s"),
    "ups.load": ("load_percent", "%"),
    "input.voltage": ("input_voltage_v", "V"),
    "output.voltage": ("output_voltage_v", "V"),
}
NUMERIC_RANGES = {
    "battery.charge": (0.0, 100.0),
    "battery.runtime": (0.0, None),
    "ups.load": (0.0, None),
    "input.voltage": (0.0, None),
    "output.voltage": (0.0, None),
}
IDENTITY_VARIABLES = ("device.mfr", "ups.mfr", "device.model", "ups.model", "device.serial", "ups.serial", "ups.firmware")
KNOWN_STATUS = frozenset({"OL", "OB", "LB", "HB", "RB", "CHRG", "DISCHRG", "BYPASS", "CAL", "OFF", "OVER", "TRIM", "BOOST", "FSD", "ALARM", "HE", "TEST"})
ABSENT_VALUES = frozenset({"", "(null)", "null", "N/A", "n/a"})


def stable_server_id(host: str, port: int) -> str:
    return "nut-server-" + sha256(f"{host}\0{port}".encode()).hexdigest()[:20]


def stable_ups_id(server_id: str, ups_name: str) -> str:
    return "nut-ups-" + sha256(f"{server_id}\0{ups_name}".encode()).hexdigest()[:20]


def normalize_variables(raw: dict[str, str]) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
    cleaned = {key: value.strip() for key, value in raw.items() if value.strip() not in ABSENT_VALUES}
    state: dict[str, Any] = {}
    units: dict[str, str] = {}
    malformed: dict[str, str] = {}
    status_raw = cleaned.get("ups.status")
    if status_raw is not None:
        tokens = status_raw.split()
        known = sorted(set(tokens) & KNOWN_STATUS)
        state.update({
            "status_raw": status_raw,
            "status_tokens": tokens,
            "status_known": known,
            "status_unknown": sorted(set(tokens) - KNOWN_STATUS),
            "on_battery": "OB" in known,
            "low_battery": "LB" in known,
            "online": "OL" in known,
        })
    for source, (target, unit) in NUMERIC_VARIABLES.items():
        if source not in cleaned:
            continue
        try:
            value = float(cleaned[source])
            if not math.isfinite(value):
                raise ValueError
        except ValueError:
            malformed[source] = "invalid_numeric"
            continue
        minimum, maximum = NUMERIC_RANGES[source]
        if value < minimum or (maximum is not None and value > maximum):
            malformed[source] = "out_of_range"
            continue
        state[target] = value
        units[target] = unit
    state["alarms"] = cleaned.get("ups.alarm")
    state["identity"] = {key: cleaned[key] for key in IDENTITY_VARIABLES if key in cleaned}
    known_sources = set(NUMERIC_VARIABLES) | {"ups.status", "ups.alarm"} | set(IDENTITY_VARIABLES)
    state["vendor_opaque"] = {key: value for key, value in cleaned.items() if key not in known_sources}
    state["malformed_variables"] = malformed
    return state, units, cleaned
