"""ThinQ status time is distinct from the time a cloud request completed."""
from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

MAX_AGE = timedelta(minutes=5)
TIME_FIELDS = {
    "timestamp": None, "timeStamp": None, "observed_at": None, "observedAt": None,
    "sample_time": None, "sampleTime": None, "sampled_at": None, "sampledAt": None,
    "timestamp_s": "s", "timestampS": "s", "timestamp_ms": "ms", "timestampMs": "ms",
}
UNIT_FIELDS = ("timestamp_unit", "timestampUnit")
SOURCE_FIELDS = ("timestamp_source", "timestampSource")
CACHE_FIELDS = ("cached", "isCached", "is_cached", "from_cache", "fromCache", "stale", "isStale", "is_stale")
TIME_METADATA = {*TIME_FIELDS, *UNIT_FIELDS, *SOURCE_FIELDS, *CACHE_FIELDS}
_ISO = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-5][0-9])"
)


def _instant(value: Any, unit: str | None) -> datetime:
    if isinstance(value, str) and _ISO.fullmatch(value) and unit is None:
        return datetime.fromisoformat(value).astimezone(UTC)
    # Only unambiguous contemporary Unix seconds or milliseconds. Never
    # reinterpret a malformed or explicitly mismatched unit as another one.
    if type(value) not in (int, float):
        raise ValueError
    if 1_000_000_000 <= value < 10_000_000_000 and unit in (None, "s"):
        return datetime.fromtimestamp(value, UTC)
    if 1_000_000_000_000 <= value < 10_000_000_000_000 and unit in (None, "ms"):
        return datetime.fromtimestamp(value / 1000, UTC)
    raise ValueError


def status_time(status: dict[str, Any], acquired: datetime) -> datetime | None:
    """Only explicit status fields can establish an observation, never config or diagnostics."""
    try:
        units = {"s": "s", "seconds": "s", "ms": "ms", "milliseconds": "ms"}
        declared = {units[status[key]] for key in UNIT_FIELDS if key in status}
        if len(declared) > 1:
            raise ValueError
        unit = next(iter(declared), None)
        instants = set()
        for key, implied in TIME_FIELDS.items():
            if key in status:
                if unit and implied and unit != implied:
                    raise ValueError
                instants.add(_instant(status[key], implied or unit))
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        raise ValueError("invalid_timestamp") from None
    if not instants:
        return None
    if len(instants) != 1:
        raise ValueError("conflicting_timestamp")
    sources = [status[key] for key in SOURCE_FIELDS if key in status]
    if any(source not in ("device", "sample", "observation", "status") or source != sources[0]
           for source in sources):
        raise ValueError("invalid_timestamp_source")
    observed = instants.pop()
    if observed > acquired:
        raise ValueError("future_timestamp")
    if acquired - observed > MAX_AGE:
        raise ValueError("stale_timestamp")
    return observed


def is_cached(payload: dict[str, Any]) -> bool:
    return (
        any(payload[key] is not False for key in CACHE_FIELDS if key in payload)
        or any(payload[key] is not True for key in ("online", "connected") if key in payload)
        or any(re.search(r"cache|stale|offline", str(payload.get(key, "")), re.I)
               for key in ("source", "dataSource", "data_source", "quality"))
    )


def current_state(state: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Age the public view even when polling has stopped."""
    observed = state.get("observed_at")
    if observed and not state.get("stale") and now - datetime.fromisoformat(observed) > MAX_AGE:
        return {
            **state, "stale": True, "observation_status": "stale_timestamp",
            "freshness": {**state.get("freshness", {}), "stale": True},
        }
    return state
