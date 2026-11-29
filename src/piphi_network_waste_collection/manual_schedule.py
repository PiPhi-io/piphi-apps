"""Deterministic evaluation of user-maintained collection schedules."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .schemas import ScheduleStream


@dataclass(frozen=True, slots=True)
class StreamSnapshot:
    stream_id: str
    waste_type: str
    previous_collection_date: str | None
    next_collection_date: str | None
    days_until_collection: int | None
    schedule_stale: bool


def validate_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Unknown schedule timezone") from exc


def local_today(timezone: str, now: datetime | None = None) -> date:
    zone = validate_timezone(timezone)
    instant = now or datetime.now(UTC)
    if instant.tzinfo is None:
        raise ValueError("The controlled clock must be timezone-aware")
    return instant.astimezone(zone).date()


def evaluate_stream(
    stream: ScheduleStream,
    timezone: str,
    *,
    now: datetime | None = None,
) -> StreamSnapshot:
    """Resolve strict previous (< today) and next (>= today) all-day dates."""
    today = local_today(timezone, now)
    candidates = _candidate_dates(stream, today)
    previous = max((item for item in candidates if item < today), default=None)
    upcoming = min((item for item in candidates if item >= today), default=None)
    return StreamSnapshot(
        stream_id=stream.id,
        waste_type=stream.waste_type,
        previous_collection_date=previous.isoformat() if previous else None,
        next_collection_date=upcoming.isoformat() if upcoming else None,
        days_until_collection=(upcoming - today).days if upcoming else None,
        schedule_stale=upcoming is None,
    )


def evaluate_schedule(
    streams: list[ScheduleStream],
    timezone: str,
    *,
    now: datetime | None = None,
) -> list[StreamSnapshot]:
    validate_timezone(timezone)
    return [evaluate_stream(stream, timezone, now=now) for stream in streams]


def _candidate_dates(stream: ScheduleStream, today: date) -> set[date]:
    candidates = set(stream.parsed_dates())
    if stream.recurrence is not None:
        candidates.update(_recurrence_candidates(stream, today))

    for exception in stream.exceptions:
        original = exception.parsed_date()
        candidates.discard(original)
        replacement = exception.parsed_replacement_date()
        if replacement is not None:
            candidates.add(replacement)
    return candidates


def _recurrence_candidates(stream: ScheduleStream, today: date) -> set[date]:
    recurrence = stream.recurrence
    assert recurrence is not None
    start = recurrence.parsed_start_date()
    end = recurrence.parsed_end_date()
    target = min(today, end) if end is not None else today
    if recurrence.frequency == "weekly":
        step = timedelta(days=7 * recurrence.interval)
        offset = max(0, (target - start).days // step.days)
        indexes = range(max(0, offset - 2), offset + 4)
        values = {start + (step * index) for index in indexes}
    else:
        today_month = target.year * 12 + target.month - 1
        start_month = start.year * 12 + start.month - 1
        offset = max(0, (today_month - start_month) // recurrence.interval)
        values = {
            value
            for index in range(max(0, offset - 2), offset + 4)
            if (value := _monthly_date(start, index * recurrence.interval)) is not None
        }
    return {
        value
        for value in values
        if value >= start and (end is None or value <= end)
    }


def _monthly_date(start: date, months: int) -> date | None:
    month_index = start.year * 12 + start.month - 1 + months
    year, zero_based_month = divmod(month_index, 12)
    month = zero_based_month + 1
    if start.day > calendar.monthrange(year, month)[1]:
        # A schedule on the 29th-31st does not invent a different date in a
        # shorter month. Users can add an explicit date or reschedule exception.
        return None
    return date(year, month, start.day)
