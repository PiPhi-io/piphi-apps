from datetime import UTC, datetime

import pytest

from piphi_network_tesla_ev import tesla


VIEW = {"device_id": "vehicle", "configId": "config", "region": "na"}
MS = 1_735_689_600_000


def read(data, previous=None, *, status="asleep", location=False, live=False):
    return tesla.normalize_vehicle_data_state(
        {**VIEW, "include_location": location}, {"state": status}, data, previous,
        source="vehicle_data" if live else "vehicle_data_cached",
        now=lambda: datetime(2025, 1, 2, tzinfo=UTC),
    )


@pytest.mark.parametrize("status", ["asleep", "disconnected", "offline", None, "unknown", "online"])
def test_cache_cannot_override_summary(status):
    state = read({"state": "online", "charge_state": {"timestamp": MS, "battery_level": 0}}, status=status)
    assert state["vehicleState"] == (status or "unknown")
    assert state["online"] is (status == "online")
    assert state["reachable"] is (status in {"asleep", "online"})
    assert state["stale"] and state["dataQuality"] == "cached"
    [(at, metrics, units)] = tesla.telemetry_batches(state)
    assert at == "2025-01-01T00:00:00Z"
    assert metrics == {"battery_level": 0, "last_refresh_at": at}
    assert units == {"battery_level": "%"}


@pytest.mark.parametrize("bad", [None, True, 0, -1, MS // 1000, str(MS), MS + 0.5,
                                 float("inf"), float("nan"), 10**100, MS + 86_400_001])
def test_undated_or_unproven_read_never_becomes_fresh(bad):
    state = read({"charge_state": {"timestamp": bad, "battery_level": 50}}, status="online", live=True)
    assert state["lastRefreshAt"] is None and state["stale"]
    assert state["dataQuality"] != "fresh"
    assert not list(tesla.telemetry_batches(state))


def test_partial_read_preserves_display_without_restamping_or_leaking_location():
    good = tesla.normalize_vehicle_data_state({**VIEW, "include_location": True},
        {"state": "online", "timestamp": MS}, {
        "charge_state": {"timestamp": MS, "battery_level": 42},
        "drive_state": {"timestamp": MS + 5, "latitude": 33.4, "longitude": -84.4, "speed": 12},
    }, now=lambda: datetime(2025, 1, 1, 0, 0, 1, tzinfo=UTC))
    assert not good["stale"] and good["latitude"] == 33.4
    partial = read({
        "charge_state": {"battery_level": 99},
        "climate_state": {"timestamp": MS + 120, "inside_temp": 18.5},
        "drive_state": {"timestamp": MS + 800, "latitude": 33.4, "speed": 45},
    }, good)
    assert partial["batteryLevel"] == 42 and partial["latitude"] is partial["speedMph"] is None
    assert partial["lastRefreshAt"] == "2025-01-01T00:00:00.120000Z"
    [(at, metrics, units)] = tesla.telemetry_batches(partial)
    assert metrics == {"inside_temp_c": 18.5, "last_refresh_at": at}
    assert units == {"inside_temp_c": "C"}
    empty = read({}, partial)
    assert empty["stale"] and empty["dataQuality"] == "last_known"
    assert empty["lastRefreshAt"] == at and not list(tesla.telemetry_batches(empty))


def test_reordered_cache_does_not_replace_newer_channel():
    good = read({"charge_state": {"battery_level": 40, "timestamp": MS}})
    older = read({"charge_state": {"battery_level": 1, "timestamp": MS - 1}}, good)
    assert older["batteryLevel"] == 40 and older["lastRefreshAt"] == good["lastRefreshAt"]
    assert not list(tesla.telemetry_batches(older))


@pytest.mark.parametrize("stamp", [MS - 1, MS, None, MS + 86_400_001])
def test_retained_connectivity_does_not_block_a_new_detail(stamp):
    first = tesla.normalize_summary_state(VIEW, {"state": "asleep", "timestamp": MS})
    state = tesla.normalize_vehicle_data_state(
        VIEW, {"state": "online", "timestamp": stamp},
        {"charge_state": {"timestamp": MS + 1, "battery_level": 56}}, first,
        now=lambda: datetime(2025, 1, 2, tzinfo=UTC),
    )
    assert state["vehicleState"] == "asleep" and not state["online"] and state["reachable"]
    assert state["sampleTimes"]["vehicleState"] == state["sampleTimes"]["online"] == MS
    assert state["stale"] and state["dataQuality"] != "fresh"
    [(at, metrics, _)] = tesla.telemetry_batches(state)
    assert metrics == {"battery_level": 56, "last_refresh_at": at}


def test_independent_summary_clock_and_equal_time_conflict():
    first = tesla.normalize_vehicle_data_state(
        VIEW, {"state": "disconnected", "timestamp": MS},
        {"charge_state": {"timestamp": MS + 50, "battery_level": 42}},
    )
    advanced = tesla.normalize_vehicle_data_state(
        VIEW, {"state": "online", "timestamp": MS + 10},
        {"charge_state": {"timestamp": MS + 50, "battery_level": 88}}, first,
    )
    assert advanced["batteryLevel"] == 42 and advanced["observedAt"] is None
    assert advanced["online"] and advanced["stale"] and advanced["dataQuality"] != "fresh"
    [(at, metrics, _)] = tesla.telemetry_batches(advanced)
    assert at == "2025-01-01T00:00:00.010000Z"
    assert metrics == {"online": True, "vehicle_state": "online"}
    conflict = tesla.normalize_summary_state(VIEW, {"state": "offline", "timestamp": MS + 10}, advanced)
    assert conflict["vehicleState"] == "online" and conflict["online"] and conflict["stale"]
    assert not list(tesla.telemetry_batches(conflict))


def test_repeated_live_observation_is_not_fresh():
    summary = {"state": "online", "timestamp": MS}
    detail = {"charge_state": {"timestamp": MS + 1, "battery_level": 24}}
    first = tesla.normalize_vehicle_data_state(VIEW, summary, detail)
    repeated = tesla.normalize_vehicle_data_state(VIEW, summary, detail, first)
    assert repeated["stale"] and repeated["observedAt"] is None
    assert not list(tesla.telemetry_batches(repeated))


def test_retained_online_cannot_promote_newer_detail_to_fresh():
    online = tesla.normalize_summary_state(VIEW, {"state": "online", "timestamp": MS})
    mixed = tesla.normalize_vehicle_data_state(
        VIEW, {"state": "online", "timestamp": MS - 1},
        {"charge_state": {"timestamp": MS + 50, "battery_level": 42}}, online,
        now=lambda: datetime(2025, 1, 1, 0, 0, 1, tzinfo=UTC),
    )
    assert mixed["online"] and "online" in mixed["retainedFields"]
    assert mixed["stale"] and mixed["dataQuality"] == "partial"
    [(at, metrics, _)] = tesla.telemetry_batches(mixed)
    assert metrics == {"battery_level": 42, "last_refresh_at": at}


def test_old_summary_cannot_restore_private_location_access():
    view = {**VIEW, "include_location": True}
    private = tesla.normalize_summary_state(view, {"state": "asleep", "timestamp": MS, "hide_private": True})
    older = tesla.normalize_vehicle_data_state(
        view, {"state": "online", "timestamp": MS - 1, "hide_private": False},
        {"drive_state": {"timestamp": MS + 1, "latitude": 33.4}}, private,
        source="vehicle_data_cached",
    )
    assert not older["includeLocation"] and older["latitude"] is None
    assert not list(tesla.telemetry_batches(older))


@pytest.mark.parametrize("mixed", [False, True])
def test_archival_live_detail_keeps_source_time_without_claiming_fresh(mixed):
    detail = {"charge_state": {"timestamp": MS, "battery_level": 23}}
    if mixed:
        detail["climate_state"] = {"timestamp": MS + 601_000, "inside_temp": 19}
    state = tesla.normalize_vehicle_data_state(
        VIEW, {"state": "online", "timestamp": MS + 601_000}, detail,
        now=lambda: datetime(2025, 1, 1, 0, 10, 1, tzinfo=UTC),
    )
    assert state["stale"] and state["dataQuality"] == ("partial" if mixed else "archival")
    batches = {at: metrics for at, metrics, _ in tesla.telemetry_batches(state)}
    assert batches["2025-01-01T00:00:00Z"]["battery_level"] == 23
    assert "battery_level" not in batches["2025-01-01T00:10:01Z"]
