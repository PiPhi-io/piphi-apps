from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from piphi_network_waste_collection.manual_schedule import (
    evaluate_schedule,
    evaluate_stream,
)
from piphi_network_waste_collection.schemas import DeviceConfig, ScheduleStream

ROOT = Path(__file__).parents[1]
FIXTURE = json.loads((ROOT / "tests/fixtures/manual-schedules.json").read_text())


def stream(**updates) -> ScheduleStream:
    payload = {"id": "refuse", "waste_type": "Refuse", "dates": ["2026-09-20"]}
    payload.update(updates)
    return ScheduleStream.model_validate(payload)


def test_frozen_fixture_has_truthful_provenance_and_multiple_waste_types() -> None:
    assert FIXTURE["provenance"]["frozen"] is True
    assert "no municipality" in FIXTURE["provenance"]["source"]
    streams = [ScheduleStream.model_validate(item) for item in FIXTURE["streams"]]
    snapshots = evaluate_schedule(streams, FIXTURE["timezone"], now=datetime(2026, 12, 31, 12, tzinfo=UTC))
    assert {item.waste_type for item in snapshots} == {"General waste", "Recycling", "Glass", "Garden"}


@pytest.mark.parametrize(
    ("frequency", "interval", "expected"),
    [("weekly", 1, "2027-01-04"), ("weekly", 2, "2027-01-11"), ("monthly", 1, "2027-01-31")],
)
def test_recurrence_and_year_rollover(frequency: str, interval: int, expected: str) -> None:
    start = "2026-12-28" if frequency == "weekly" else "2026-12-31"
    item = stream(dates=[], recurrence={"frequency": frequency, "interval": interval, "start_date": start})
    snapshot = evaluate_stream(item, "UTC", now=datetime(2027, 1, 1, tzinfo=UTC))
    assert snapshot.next_collection_date == expected


def test_monthly_schedule_never_fabricates_short_month_date() -> None:
    item = stream(dates=[], recurrence={"frequency": "monthly", "start_date": "2026-01-31"})
    assert evaluate_stream(item, "UTC", now=datetime(2026, 2, 1, tzinfo=UTC)).next_collection_date == "2026-03-31"


def test_explicit_dates_skip_and_reschedule_are_applied() -> None:
    item = stream(
        dates=["2026-09-20", "2026-09-27", "2026-10-04"],
        exceptions=[
            {"date": "2026-09-20", "action": "skip"},
            {"date": "2026-09-27", "action": "reschedule", "replacement_date": "2026-09-28"},
        ],
    )
    snapshot = evaluate_stream(item, "UTC", now=datetime(2026, 9, 20, 8, tzinfo=UTC))
    assert snapshot.next_collection_date == "2026-09-28"
    assert snapshot.days_until_collection == 8


def test_next_includes_local_today_and_previous_is_strictly_earlier_across_dst() -> None:
    item = stream(dates=["2026-03-28", "2026-03-29", "2026-03-30"])
    snapshot = evaluate_stream(item, "Europe/London", now=datetime(2026, 3, 29, 23, 30, tzinfo=UTC))
    assert snapshot.previous_collection_date == "2026-03-29"
    assert snapshot.next_collection_date == "2026-03-30"
    assert snapshot.days_until_collection == 0


def test_same_day_boundary_uses_configured_timezone() -> None:
    item = stream(dates=["2026-09-19", "2026-09-20"])
    before_midnight = evaluate_stream(item, "America/Los_Angeles", now=datetime(2026, 9, 20, 6, 59, tzinfo=UTC))
    after_midnight = evaluate_stream(item, "America/Los_Angeles", now=datetime(2026, 9, 20, 7, 0, tzinfo=UTC))
    assert before_midnight.next_collection_date == "2026-09-19"
    assert after_midnight.previous_collection_date == "2026-09-19"
    assert after_midnight.next_collection_date == "2026-09-20"


def test_exhausted_explicit_schedule_is_stale_without_fabricated_next_date() -> None:
    snapshot = evaluate_stream(stream(dates=["2026-01-01"]), "UTC", now=datetime(2026, 2, 1, tzinfo=UTC))
    assert snapshot.previous_collection_date == "2026-01-01"
    assert snapshot.next_collection_date is None
    assert snapshot.days_until_collection is None
    assert snapshot.schedule_stale is True


def test_setup_validation_rejects_duplicates_bad_dates_timezones_and_empty_streams() -> None:
    base = {"id": "home", "schedule_timezone": "UTC", "streams": [{"id": "waste", "waste_type": "Waste", "dates": ["2026-01-01"]}]}
    DeviceConfig.model_validate(base)
    for update in (
        {"streams": base["streams"] * 2},
        {"schedule_timezone": "Not/A_Zone"},
        {"streams": [{"id": "waste", "waste_type": "Waste", "dates": ["2026-02-30"]}]},
        {"streams": [{"id": "waste", "waste_type": "Waste"}]},
    ):
        with pytest.raises((ValidationError, ValueError)):
            DeviceConfig.model_validate({**base, **update})


@given(
    start=st.dates(min_value=date(2000, 1, 1), max_value=date(2090, 12, 31)),
    weeks=st.integers(min_value=0, max_value=500),
    interval=st.integers(min_value=1, max_value=8),
)
def test_weekly_property_never_returns_non_occurrence(start: date, weeks: int, interval: int) -> None:
    today = start + timedelta(weeks=weeks)
    item = stream(dates=[], recurrence={"frequency": "weekly", "interval": interval, "start_date": start.isoformat()})
    snapshot = evaluate_stream(item, "UTC", now=datetime.combine(today, datetime.min.time(), tzinfo=UTC))
    assert snapshot.next_collection_date is not None
    returned = date.fromisoformat(snapshot.next_collection_date)
    assert returned >= today
    assert (returned - start).days % (7 * interval) == 0
