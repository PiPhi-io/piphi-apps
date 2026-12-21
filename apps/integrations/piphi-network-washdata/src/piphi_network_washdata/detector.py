from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from math import isfinite
from typing import Any

from piphi_runtime_kit_python import SourceTelemetryPoint

from .persistence import CycleState
from .schemas import DeviceConfig

MAX_BACKLOG_POINTS = 2000
STATUS_METRICS = {"connected", "available", "online", "stale"}


def utc(at: datetime) -> datetime:
    return at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)


def _seconds(start: str, finish: str) -> float:
    return (
        utc(datetime.fromisoformat(finish)) - utc(datetime.fromisoformat(start))
    ).total_seconds()


def _blocked(point: SourceTelemetryPoint) -> bool | None:
    if point.metric not in STATUS_METRICS:
        return None
    value = str(point.value).strip().lower()
    if value not in {"true", "false", "1", "0", "1.0", "0.0", "on", "off"}:
        return None
    enabled = value in {"true", "1", "1.0", "on"}
    return enabled if point.metric == "stale" else not enabled


def _superseded(state: CycleState, metric: str, stamp: str) -> bool:
    # Only a strictly newer verified positive for this metric wins.
    positive = state.positive_at.get(metric)
    return positive is not None and _seconds(positive, stamp) < 0


def _block(state: CycleState, metric: str, stamp: str | None) -> None:
    already_blocked = metric in state.blocked_metrics
    if not already_blocked:
        state.blocked_metrics.append(metric)
    # A blocked metric without a timestamp requires the conservative sample
    # cutoff until recovery, regardless of the order other faults arrive in.
    if stamp is None:
        state.fault_at.pop(metric, None)
        return
    previous = state.fault_at.get(metric)
    if not already_blocked or (previous and _seconds(previous, stamp) > 0):
        state.fault_at[metric] = stamp
    if not state.status_at or _seconds(state.status_at, stamp) > 0:
        state.status_at = stamp


def abort_backlog(
    state: CycleState,
    extra: list[SourceTelemetryPoint] | None = None,
    *,
    now: datetime | None = None,
) -> None:
    """A broken batch can inhibit detection, but cannot prove recovery."""
    pending = [SourceTelemetryPoint.model_validate(p) for p in state.backlog]
    for point in pending + (extra or []):
        # Unknown is unsafe for a status metric, but ordinary measurements
        # are not connectivity evidence in either direction.
        if not point.metric or point.metric not in STATUS_METRICS:
            continue
        blocked = _blocked(point)
        if blocked is False:
            continue
        at = utc(point.collected_at)
        if now is not None and at > now:
            # Fail closed without treating a future timestamp as a watermark.
            _block(state, point.metric, None)
            continue
        stamp = at.isoformat()
        if blocked is True and _superseded(state, point.metric, stamp):
            continue
        _block(state, point.metric, stamp)
    state.break_continuity()


def apply_points(
    original: CycleState,
    points: list[SourceTelemetryPoint],
    config: DeviceConfig,
    *,
    already_processed: set[str],
    now: datetime | None = None,
    stale_after_seconds: int | None = None,
    has_more: bool = False,
    source_stale: bool = False,
) -> tuple[CycleState, list[str], list[tuple[str, dict[str, Any]]]]:
    state = deepcopy(original)
    accepted: list[str] = []
    events: list[tuple[str, dict[str, Any]]] = []
    unseen = []
    seen = set(already_processed)
    for point in points:
        if point.event_id in seen:
            continue
        seen.add(point.event_id)
        accepted.append(point.event_id)
        unseen.append(point)

    # Feed sequence is not source time. No timestamp on a nonterminal page
    # proves that all earlier status rows have arrived. Stage without detecting.
    size = state.backlog_size + len(points)
    relevant = [p for p in unseen if p.metric in STATUS_METRICS or p.metric == config.power_metric]
    incomplete = (
        state.discard_until_end
        or source_stale
        or size > MAX_BACKLOG_POINTS
        or (not unseen and (has_more or state.backlog_size > 0))
        or any(
            (p.metric in STATUS_METRICS and _blocked(p) is None)
            or (now is not None and utc(p.collected_at) > now)
            or (
                p.metric == config.power_metric
                and (
                    p.value_kind != "number"
                    or not isinstance(p.value, int | float)
                    or not isfinite(p.value)
                )
            )
            for p in relevant
        )
    )
    if incomplete:
        abort_backlog(state, relevant, now=now)
        state.discard_until_end = has_more
        state.stale = True
        return state, accepted, events
    if has_more:
        state.backlog_size = size
        # IDs are committed separately. Do not retain arbitrary source text/units.
        for point in relevant:
            row = point.model_dump(mode="json", exclude={"unit"})
            row["unit"] = None
            state.backlog.append(row)
        return state, accepted, events
    unseen = [SourceTelemetryPoint.model_validate(p) for p in state.backlog] + relevant
    state.backlog.clear()
    state.backlog_size = 0
    unseen.sort(key=lambda p: (utc(p.collected_at), _blocked(p) is None, _blocked(p) is True))
    max_gap = min(
        config.max_sample_gap_seconds, stale_after_seconds or config.max_sample_gap_seconds
    )
    for point in unseen:
        at = utc(point.collected_at)
        observed_at = at.isoformat()
        blocked = _blocked(point)
        if blocked is not None and point.metric:
            if _superseded(state, point.metric, observed_at):
                continue
            if blocked:
                _block(state, point.metric, observed_at)
                state.break_continuity()
                state.stale = True
            else:
                if now and stale_after_seconds and (now - at).total_seconds() > stale_after_seconds:
                    continue
                if point.metric in state.blocked_metrics:
                    # An undated fault (e.g. future input) cannot be ordered
                    # against late evidence. Keep the existing sample cutoff.
                    if (
                        point.metric not in state.fault_at
                        and state.last_sample_at
                        and _seconds(state.last_sample_at, observed_at) < 0
                    ):
                        continue
                    fault = state.fault_at.get(point.metric, state.status_at)
                    if fault and _seconds(fault, observed_at) <= 0:
                        continue
                    state.blocked_metrics.remove(point.metric)
                    state.fault_at.pop(point.metric, None)
                state.positive_at[point.metric] = observed_at
            if not state.status_at or _seconds(state.status_at, observed_at) > 0:
                state.status_at = observed_at
            continue
        if (
            state.blocked_metrics
            or (state.status_at and _seconds(state.status_at, observed_at) < 0)
            or point.metric != config.power_metric
            or point.value_kind != "number"
            or not isinstance(point.value, int | float)
            or not isfinite(point.value)
            or (now and stale_after_seconds and (now - at).total_seconds() > stale_after_seconds)
        ):
            continue
        if state.last_sample_at:
            gap = _seconds(state.last_sample_at, observed_at)
            if gap <= 0:
                continue
            if gap > max_gap:
                state.break_continuity()
        state.stale = False
        power = float(point.value)
        if (
            state.last_sample_at is not None
            and state.last_sample_power_w is not None
            and state.cycle_active
        ):
            elapsed = _seconds(state.last_sample_at, observed_at)
            state.cycle_energy_kwh += (
                ((state.last_sample_power_w + power) / 2.0) * elapsed / 3_600_000.0
            )
        state.power_w = power
        state.last_sample_at = observed_at
        state.last_sample_power_w = power

        if not state.cycle_active:
            if power >= config.start_threshold_w:
                if state.start_candidate_count == 0:
                    state.start_candidate_at = observed_at
                state.start_candidate_count += 1
                if state.start_candidate_count >= config.start_debounce_samples:
                    state.cycle_state = "running"
                    state.cycle_started_at = state.start_candidate_at or observed_at
                    state.cycle_finished_at = None
                    state.cycle_duration_s = None
                    state.cycle_energy_kwh = 0.0
                    state.peak_power_w = power
                    state.start_candidate_count = 0
                    state.start_candidate_at = None
                    events.append(
                        ("cycle.started", {"started_at": state.cycle_started_at, "power_w": power})
                    )
            else:
                state.start_candidate_count = 0
                state.start_candidate_at = None
        else:
            state.peak_power_w = max(state.peak_power_w or power, power)
            if power <= config.stop_threshold_w:
                state.stop_candidate_count += 1
                if state.stop_candidate_count >= config.stop_debounce_samples:
                    state.cycle_state = "idle"
                    state.cycle_finished_at = observed_at
                    state.cycle_duration_s = _seconds(
                        state.cycle_started_at or observed_at, observed_at
                    )
                    state.lifetime_cycle_count += 1
                    state.stop_candidate_count = 0
                    events.append(
                        (
                            "cycle.finished",
                            {
                                "finished_at": observed_at,
                                "duration_s": state.cycle_duration_s,
                                "energy_kwh": state.cycle_energy_kwh,
                            },
                        )
                    )
            else:
                state.stop_candidate_count = 0
    return state, accepted, events
