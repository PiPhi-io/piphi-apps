from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from piphi_runtime_kit_python import (
    CoreSourceUnavailableError,
    CoreUnavailableError,
    SourceBinding,
    SourceTelemetryClient,
    SourceTelemetryPage,
    SourceTelemetryPoint,
)

from piphi_network_washdata import state
from piphi_network_washdata.main import app
from piphi_network_washdata.persistence import CycleStore
from piphi_network_washdata.schemas import DeviceConfig

NOW = datetime(2026, 1, 1, 0, 1, tzinfo=UTC)


class FakeSourceClient:
    def __init__(self) -> None:
        self.pages: list[SourceTelemetryPage | Exception] = []
        self.cursors = []
        self.deliveries = []
        self.bindings = [
            SourceBinding(
                binding_id="binding-1",
                binding_key="appliance_power",
                consumer_config_id="config-1",
                source_identity_id="source-1",
                canonical_device_id="device-1",
                source_status="active",
                stale_after_seconds=60,
            )
        ]

    async def list_bindings(self, **_kwargs):
        return self.bindings

    async def read_telemetry(self, **_kwargs):
        self.cursors.append(_kwargs["cursor"])
        item = self.pages.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _page(cursor: str, powers: list[float], *, stale=False, start=0) -> SourceTelemetryPage:
    base = NOW - timedelta(seconds=60)
    points = [
        SourceTelemetryPoint(
            event_id=f"event-{index}",
            metric="power_w",
            value=power,
            value_kind="number",
            unit="W",
            collected_at=base + timedelta(seconds=index * 10),
            received_at=base + timedelta(seconds=index * 10),
        )
        for index, power in enumerate(powers, start)
    ]
    return SourceTelemetryPage(
        binding_id="binding-1",
        canonical_device_id="device-1",
        points=points,
        next_cursor=cursor,
        has_more=False,
        stale=stale,
        latest_collected_at=points[-1].collected_at if points else None,
    )


@pytest.fixture(autouse=True)
async def isolated_runtime(tmp_path, monkeypatch: pytest.MonkeyPatch, provisioned):
    fake = FakeSourceClient()
    monkeypatch.setattr(state, "source_client", fake)
    monkeypatch.setattr(state, "store", CycleStore(tmp_path / "state.sqlite3"))
    monkeypatch.setattr(state, "_now", lambda: NOW)
    monkeypatch.setattr(
        state, "schedule_telemetry_delivery", lambda **kw: fake.deliveries.append(kw)
    )
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    state.registry.recent_events.clear()
    state.runtime_data.configs.clear()
    state.runtime_data.locks.clear()
    state.runtime_data.next_poll_at.clear()
    yield fake


@pytest.mark.anyio
async def test_source_page_is_committed_replayed_and_recovered(
    isolated_runtime: FakeSourceClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await state.apply_config(
        DeviceConfig(
            id="config-1",
            container_id="container-1",
            start_debounce_samples=2,
            stop_debounce_samples=3,
        )
    )
    isolated_runtime.pages.append(_page("cursor-1", [0, 20, 30, 40, 2, 1, 0]))
    result = await state.refresh_config("config-1")
    assert result["lifetime_cycle_count"] == 1
    assert state.store.load("config-1").next_cursor == "cursor-1"

    # Simulate a process restart: volatile registry/config state disappears,
    # while the SQLite volume and Core-owned binding remain.
    state.registry.entries.clear()
    state.registry.state_snapshots.clear()
    state.runtime_data.configs.clear()
    state.runtime_data.locks.clear()
    state.runtime_data.next_poll_at.clear()
    await state.apply_config(
        DeviceConfig(
            id="config-1",
            container_id="container-1",
            start_debounce_samples=2,
            stop_debounce_samples=3,
        )
    )
    restarted = state.store.load("config-1")
    assert restarted is not None and restarted.next_cursor == "cursor-1"
    assert restarted.lifetime_cycle_count == 1

    isolated_runtime.pages.append(_page("cursor-2", [0, 20, 30, 40, 2, 1, 0]))
    replay = await state.refresh_config("config-1")
    assert replay["processed_event_count"] == 0
    assert replay["lifetime_cycle_count"] == 1

    fresh = _page("cursor-4", [2], start=7)
    fresh_at = NOW + timedelta(seconds=10)
    monkeypatch.setattr(state, "_now", lambda: fresh_at)
    isolated_runtime.pages.extend([_page("cursor-3", [], stale=True), fresh])
    assert (await state.refresh_config("config-1"))["detector_status"] == "stale"
    assert (await state.refresh_config("config-1"))["detector_status"] == "healthy"
    event_types = [event["event_type"] for event in state.registry.recent_events]
    assert event_types.count("cycle.started") == 1
    assert event_types.count("cycle.finished") == 1
    assert "detector.degraded" in event_types
    assert "detector.recovered" in event_types


@pytest.mark.anyio
async def test_unavailable_source_preserves_last_state_as_stale(
    isolated_runtime: FakeSourceClient,
) -> None:
    await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    isolated_runtime.pages.append(
        CoreSourceUnavailableError(
            operation="source_telemetry_read",
            url="http://core",
            message="gone",
            retryable=False,
            status_code=410,
        )
    )
    result = await state.refresh_config("config-1")
    assert result["detector_status"] == "unavailable"
    assert result["stale"] is True


@pytest.mark.anyio
async def test_transient_source_failure_is_degraded_and_recoverable(
    isolated_runtime: FakeSourceClient,
) -> None:
    await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    isolated_runtime.pages.extend(
        [
            CoreUnavailableError(
                operation="source_telemetry_read",
                url="http://core",
                message="offline",
                retryable=True,
            ),
            _page("cursor-1", [0]),
        ]
    )
    assert (await state.refresh_config("config-1"))["detector_status"] == "degraded"
    assert (await state.refresh_config("config-1"))["detector_status"] == "healthy"


@pytest.mark.anyio
@pytest.mark.parametrize("reason", ["stale", "backlog", "disconnect"])
async def test_invalid_power_cannot_make_a_cycle(isolated_runtime, reason):
    fake = isolated_runtime
    await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    page = _page(
        "consumed",
        [20, 30, 0, 0, 0],
        stale=reason == "stale",
        start=-10 if reason == "backlog" else 0,
    )
    if reason == "backlog":
        page = page.model_copy(update={"latest_collected_at": NOW, "has_more": True})
    if reason == "disconnect":
        for point in page.points[:2]:
            page.points.append(
                point.model_copy(
                    update={
                        "metric": "connected",
                        "value": 0.0,
                        "event_id": "offline-" + point.event_id,
                    }
                )
            )
    fake.pages.append(page)
    result = await state.refresh_config("config-1")
    assert result["lifetime_cycle_count"] == 0
    assert not any(e["event_type"].startswith("cycle.") for e in state.registry.recent_events)
    if reason != "disconnect":
        assert result["last_sample_at"] is None and result["stale"]
        assert not any("power_w" in d["metrics"] for d in fake.deliveries)
    assert state.store.load("config-1").next_cursor == "consumed"


@pytest.mark.anyio
async def test_stale_stop_replay_and_empty_reads_cannot_finish_or_recover(isolated_runtime):
    fake = isolated_runtime
    await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    stop = _page("stop", [0, 0, 0], start=2, stale=True)
    fake.pages.extend(
        [
            _page("run", [20, 30]),
            stop,
            stop.model_copy(update={"stale": False}),
            _page("empty", []).model_copy(update={"latest_collected_at": NOW}),
            _page("new", [0, 0], start=5),
        ]
    )
    running = await state.refresh_config("config-1")
    assert running["cycle_active"]
    assert fake.deliveries[-1].get("timestamp") == running["last_sample_at"]
    fake.deliveries.clear()
    for _ in range(3):
        result = await state.refresh_config("config-1")
        assert result["stale"] and result["cycle_active"]
        assert result["last_sample_at"] == running["last_sample_at"]
        assert result["power_w"] == 30 and result["lifetime_cycle_count"] == 0
    assert not any("power_w" in d["metrics"] for d in fake.deliveries)
    recovered = await state.refresh_config("config-1")
    assert recovered["cycle_active"] and recovered["connected"]
    assert recovered["cycle_energy_kwh"] == running["cycle_energy_kwh"]
    assert fake.cursors == [None, "run", "stop", "stop", "empty"]


@pytest.mark.anyio
async def test_refresh_receipts_require_a_new_power_observation(isolated_runtime, provisioned):
    fake = isolated_runtime
    await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    sample = _page("fresh", [23], start=5)
    fake.pages.extend([_page("stale", [10], stale=True), _page("empty", []), sample, sample])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=provisioned
    ) as c:
        path = "/state?refresh=true&refresh_request_id=check"
        receipt = (await c.get(path)).json()["refresh"]
        assert receipt["status"] == "failed" and not receipt["performed"]
        command = {"command": "refresh", "config_id": "config-1"}
        assert (await c.post("/command", json=command)).json()["status"] == "failed"
        receipt = (await c.get(path)).json()["refresh"]
        assert (
            receipt["performed"]
            and receipt["observed_at"] == sample.points[0].collected_at.isoformat()
        )
        assert (await c.post("/command", json=command)).json()["status"] == "failed"


@pytest.mark.anyio
async def test_split_disconnect_and_reconnect_require_new_evidence(isolated_runtime):
    fake = isolated_runtime
    config = DeviceConfig(id="config-1", container_id="container-1")
    await state.apply_config(config)
    run = _page("first", [20, 30])
    offline = run.points[-1].model_copy(
        update={
            "metric": "connected",
            "value": 0,
            "event_id": "offline",
        }
    )
    more = _page("second", [40, 50], start=2)
    more.points.insert(0, offline)
    online = _page("third", [60], start=4)
    online.points.append(
        online.points[0].model_copy(
            update={
                "metric": "connected",
                "value": 1,
                "event_id": "online",
            }
        )
    )
    fake.pages.extend(
        [run.model_copy(update={"has_more": True}), more, online, _page("fourth", [70], start=5)]
    )
    assert not (await state.refresh_config("config-1"))["cycle_active"]
    await state.apply_config(config)
    disconnected = await state.refresh_config("config-1")
    assert disconnected["stale"] and disconnected["power_w"] == 20
    assert not (await state.refresh_config("config-1"))["cycle_active"]
    assert (await state.refresh_config("config-1"))["cycle_active"]
    assert [e["event_type"] for e in state.registry.recent_events].count("cycle.started") == 1


@pytest.mark.anyio
async def test_power_before_reconnect_in_later_page_is_not_lost(isolated_runtime):
    await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    offline = _page("offline", [0])
    offline.points[0] = offline.points[0].model_copy(update={"metric": "connected"})
    first = _page("power", [25, 30], start=1)
    online = _page("online", [1], start=1)
    online.points[0] = online.points[0].model_copy(
        update={"metric": "connected", "event_id": "online"}
    )
    isolated_runtime.pages.extend([offline, first.model_copy(update={"has_more": True}), online])
    await state.refresh_config("config-1")
    assert not (await state.refresh_config("config-1"))["observed"]
    result = await state.refresh_config("config-1")
    assert result["cycle_active"] and result["power_w"] == 30
    assert result["cycle_started_at"] == first.points[0].collected_at.isoformat()


@pytest.mark.anyio
async def test_interleaved_disconnect_waits_for_end_even_after_restart(isolated_runtime):
    config = DeviceConfig(id="config-1", container_id="container-1")
    await state.apply_config(config)
    first = _page("partial", [24, 30, 35], start=2)
    other = _page("interleaved", [40], start=1)
    other.points[0] = other.points[0].model_copy(update={"metric": "voltage"})
    last = _page("end", [0], start=2)
    last.points[0] = last.points[0].model_copy(update={"metric": "connected", "event_id": "down"})
    isolated_runtime.pages.extend(
        [
            first.model_copy(update={"has_more": True}),
            other.model_copy(update={"has_more": True}),
            last,
        ]
    )
    for cursor in ("partial", "interleaved", "end"):
        result = await state.refresh_config("config-1")
        assert not result["cycle_active"] and not result["observed"]
        assert state.store.load("config-1").next_cursor == cursor
        await state.apply_config(config)
    assert not any(e["event_type"].startswith("cycle.") for e in state.registry.recent_events)


@pytest.mark.anyio
@pytest.mark.parametrize("interrupt", ["failure", "empty"])
async def test_incomplete_backlog_cannot_recover_from_empty_or_tail(isolated_runtime, interrupt):
    await state.apply_config(
        DeviceConfig(id="config-1", container_id="container-1", start_debounce_samples=1)
    )
    first = _page("partial", [30], start=1).model_copy(update={"has_more": True})
    tail = _page("end", []).model_copy(update={"latest_collected_at": NOW})
    isolated_runtime.pages.append(first)
    if interrupt == "failure":
        isolated_runtime.pages.append(
            CoreUnavailableError(
                operation="source_telemetry_read",
                url="http://offline",
                message="lost",
                retryable=True,
            )
        )
    isolated_runtime.pages.append(tail)
    while isolated_runtime.pages:
        result = await state.refresh_config("config-1")
        assert result["stale"] and not result["observed"] and result["power_w"] is None
    assert state.store.load("config-1").next_cursor == "end"
    isolated_runtime.pages.append(_page("new", [50], start=3))
    assert (await state.refresh_config("config-1"))["cycle_active"]


def _flag(point, metric, value):
    return point.model_copy(
        update={
            "event_id": f"{metric}-{point.event_id}",
            "metric": metric,
            "value": float(value) if isinstance(value, int) else value,
            "value_kind": "string" if isinstance(value, str) else "number",
            "unit": None,
        }
    )


@pytest.mark.anyio
@pytest.mark.parametrize("running", [False, True])
async def test_late_disconnect_breaks_debounce_across_restart(isolated_runtime, running, monkeypatch):
    config = DeviceConfig(id="config-1", start_debounce_samples=2, stop_debounce_samples=2)
    await state.apply_config(config)
    first = _page("first", [20, 30, 0] if running else [20], start=2 if running else 4)
    down = _page("down", [0], start=3)
    down.points[0] = _flag(down.points[0], "connected", "false")
    power = _page("power", [0 if running else 30], start=5)
    isolated_runtime.pages.extend([first, down, power])
    before = await state.refresh_config("config-1")
    fault = await state.refresh_config("config-1")
    state.store = CycleStore(state.store.path)
    await state.apply_config(config)
    result = await state.refresh_config("config-1")
    assert result["cycle_active"] == running
    for snapshot in (fault, result):
        assert snapshot["detector_status"] == "stale" and not snapshot["observed"]
        assert snapshot["power_w"] == before["power_w"]
        assert snapshot["last_sample_at"] == before["last_sample_at"]
    saved = state.store.load("config-1")
    assert saved.start_candidate_count == saved.stop_candidate_count == 0
    assert saved.next_cursor == "power" and isolated_runtime.cursors[-1] == "down"
    assert state.store.processed("config-1", down.points[0].event_id)
    assert state.store.processed("config-1", power.points[0].event_id)

    recovery = _page("up", [0 if running else 35], start=6)
    recovery.points.append(_flag(recovery.points[0], "connected", 1))
    final = _page("final", [0 if running else 40], start=7)
    isolated_runtime.pages.extend([recovery, final, final])
    fresh = await state.refresh_config("config-1")
    assert fresh["detector_status"] == "healthy" and fresh["cycle_active"] == running
    monkeypatch.setattr(state, "_now", lambda: NOW + timedelta(seconds=10))
    assert (await state.refresh_config("config-1"))["cycle_active"] != running
    assert (await state.refresh_config("config-1"))["processed_event_count"] == 0
    events = [e["event_type"] for e in state.registry.recent_events]
    assert events.count("cycle.started") == 1
    assert events.count("cycle.finished") == int(running)


@pytest.mark.anyio
@pytest.mark.parametrize("metric", ["connected", "online"])
async def test_late_disconnect_only_superseded_by_matching_positive(isolated_runtime, metric):
    config = DeviceConfig(id="config-1", start_debounce_samples=2)
    await state.apply_config(config)
    first = _page("first", [20], start=4)
    first.points.append(_flag(first.points[0], metric, 1))
    down = _page("down", [0], start=3)
    down.points[0] = _flag(down.points[0], "connected", 0)
    isolated_runtime.pages.extend([first, down, _page("power", [30], start=5)])
    await state.refresh_config("config-1")
    state.store = CycleStore(state.store.path)
    await state.apply_config(config)
    await state.refresh_config("config-1")
    result = await state.refresh_config("config-1")
    assert result["cycle_active"] == (metric == "connected")
    assert result["stale"] == (metric != "connected")


@pytest.mark.anyio
@pytest.mark.parametrize("staged", [False, True])
@pytest.mark.parametrize(
    "metric,index,value,can_resume",
    [
        ("connected", 3, 0, True),
        ("online", 3, 0, False),
        ("connected", 4, 0, False),
        ("connected", 3, "unknown", False),
    ],
)
async def test_aborted_disconnect_respects_verified_status(
    isolated_runtime, staged, metric, index, value, can_resume
):
    config = DeviceConfig(id="config-1", start_debounce_samples=2)
    await state.apply_config(config)
    first = _page("first", [20], start=4)
    first.points.append(_flag(first.points[0], metric, 1))
    down = _page("down", [0], start=index, stale=not staged)
    down.points[0] = _flag(down.points[0], "connected", value).model_copy(
        update={"event_id": "late-fault"}
    )
    isolated_runtime.pages.extend([first, down.model_copy(update={"has_more": staged})])
    if staged:
        isolated_runtime.pages.append(_page("abort", [], stale=True))
    isolated_runtime.pages.append(_page("power", [30], start=5))
    await state.refresh_config("config-1")
    state.store = CycleStore(state.store.path)
    await state.apply_config(config)
    if staged:
        assert (await state.refresh_config("config-1"))["has_more"]
    aborted = await state.refresh_config("config-1")
    assert aborted["stale"] and not aborted["observed"]
    assert state.store.load("config-1").start_candidate_count == 0
    state.store = CycleStore(state.store.path)
    await state.apply_config(config)
    result = await state.refresh_config("config-1")
    assert result["observed"] == can_resume
    assert result["stale"] != can_resume
    assert not result["cycle_active"]


@pytest.mark.anyio
@pytest.mark.parametrize("order", [(1, 7), (7, 1)])
async def test_undated_fault_keeps_sample_cutoff_across_dated_faults(isolated_runtime, order):
    config = DeviceConfig(id="config-1")
    await state.apply_config(config)
    isolated_runtime.pages.append(_page("first", [20], start=4))
    await state.refresh_config("config-1")
    for index in order:
        down = _page(str(index), [0], start=index)
        down.points[0] = _flag(down.points[0], "connected", 0)
        isolated_runtime.pages.append(down)
        assert (await state.refresh_config("config-1"))["stale"]
    state.store = CycleStore(state.store.path)
    await state.apply_config(config)
    late = _page("late", [30], start=5)
    late.points.append(_flag(_page("old", [1], start=3).points[0], "connected", 1))
    fresh = _page("fresh", [35], start=6)
    fresh.points.append(_flag(fresh.points[0], "connected", 1))
    isolated_runtime.pages.extend([late, fresh])
    blocked = await state.refresh_config("config-1")
    assert blocked["stale"] and blocked["power_w"] == 20
    assert (await state.refresh_config("config-1"))["observed"]


@pytest.mark.anyio
async def test_malformed_status_requires_each_explicit_recovery_after_restart(isolated_runtime):
    config = DeviceConfig(id="config-1", start_debounce_samples=1)
    await state.apply_config(config)
    bad = _page("bad", [20])
    metrics = ["connected", "online", "available", "stale"]
    bad.points.extend(_flag(bad.points[0], metric, "unknown") for metric in metrics)
    isolated_runtime.pages.extend([bad, _page("power", [27], start=1)])
    await state.refresh_config("config-1")
    state.store = CycleStore(state.store.path)
    await state.apply_config(config)
    assert not (await state.refresh_config("config-1"))["observed"]
    for index, metric in enumerate(metrics, 2):
        recovery = _page(metric, [32], start=index)
        recovery.points.append(_flag(recovery.points[0], metric, int(metric != "stale")))
        isolated_runtime.pages.append(recovery)
        result = await state.refresh_config("config-1")
        assert result["cycle_active"] == (metric == "stale")
        assert result["observed"] == (metric == "stale")


@pytest.mark.anyio
async def test_old_status_cannot_clear_malformed_flag(isolated_runtime):
    await state.apply_config(DeviceConfig(id="config-1", start_debounce_samples=1))
    bad = _page("invalid", [20], start=1)
    bad.points.append(_flag(bad.points[0], "online", "invalid"))
    too_early = _page("conflict", [21], start=2)
    too_early.points.append(
        _flag(bad.points[0], "online", 1).model_copy(update={"event_id": "other"})
    )
    isolated_runtime.pages.extend([bad, too_early])
    await state.refresh_config("config-1")
    assert not (await state.refresh_config("config-1"))["observed"]


@pytest.mark.anyio
async def test_manual_routes_each_consume_one_page(isolated_runtime, provisioned):
    await state.apply_config(DeviceConfig(id="config-1", page_size=1))
    for index in range(3):
        isolated_runtime.pages.append(
            _page(str(index), [26], start=index).model_copy(
                update={"has_more": index < 2, "latest_collected_at": NOW}
            )
        )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=provisioned
    ) as client:
        command = {"command": "refresh", "config_id": "config-1"}
        assert not (await client.post("/command", json=command)).json()["ok"]
        assert isolated_runtime.cursors == [None]
        path = "/state?refresh=true&refresh_request_id=check"
        assert not (await client.get(path)).json()["refresh"]["performed"]
        assert isolated_runtime.cursors == [None, "0"]
        assert (await client.post("/command", json=command)).json()["ok"]
        assert isolated_runtime.cursors == [None, "0", "1"]


@pytest.mark.anyio
@pytest.mark.parametrize("length", [2000, 2001, 2002])
async def test_actual_backlog_limit_restart_and_terminal_recovery(isolated_runtime, length):
    config = DeviceConfig(id="config-1", page_size=500, start_debounce_samples=1)
    await state.apply_config(config)
    template = _page("template", [25], start=1)
    for offset in range(0, length, 500):
        end = min(length, offset + 500)
        # Exercise a restart *after* overflow, before the discarded terminal page.
        if length == 2002 and offset == 2000:
            end = 2001
        points = []
        for n in range(offset, end):
            at = NOW - timedelta(seconds=40) + timedelta(milliseconds=n)
            point = template.points[0].model_copy(
                update={
                    "event_id": f"row-{n}",
                    "collected_at": at,
                    "received_at": at,
                }
            )
            if length > 2000 and n in (0, 2000):
                point = _flag(point, "online" if n == 0 else "available", 0)
            points.append(point)
        isolated_runtime.pages.append(
            template.model_copy(
                update={
                    "points": points,
                    "next_cursor": str(end),
                    "has_more": end < length,
                    "latest_collected_at": NOW,
                }
            )
        )
        result = await state.refresh_config("config-1")
        state.store = CycleStore(state.store.path)
        await state.apply_config(config)
        saved = state.store.load("config-1")
        assert saved.next_cursor == str(end) and state.store.processed(
            "config-1", points[-1].event_id
        )
        if end < length and end <= 2000:
            assert len(saved.backlog) == end and not result["observed"]
    if length == 2000:
        assert result["cycle_active"] and result["observed"] and not saved.backlog
        return
    assert not saved.backlog and not saved.cycle_active
    assert set(saved.blocked_metrics) == {"online", "available"}
    if length == 2002:
        assert saved.discard_until_end
        tail = _page("2002", [40], start=3)
        isolated_runtime.pages.append(tail)
        assert not (await state.refresh_config("config-1"))["observed"]
    committed = state.store.load("config-1")
    assert committed.next_cursor == str(length) and not committed.discard_until_end
    recovery = _page("fresh", [42], start=5)
    recovery.points.extend(_flag(recovery.points[0], k, 1) for k in ("online", "available"))
    isolated_runtime.pages.extend([_page("blocked", [42], start=4), recovery])
    assert not (await state.refresh_config("config-1"))["observed"]
    assert (await state.refresh_config("config-1"))["cycle_active"]
    assert isolated_runtime.cursors[-2:] == [str(length), "blocked"]


@pytest.mark.anyio
async def test_background_catchup_is_fair_bounded_and_backs_off(isolated_runtime, monkeypatch):
    clock = [100.0]
    counts = dict.fromkeys(("fast", "other", "stalled", "failed", "last"), 0)
    monkeypatch.setattr(state, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    binding = isolated_runtime.bindings[0]
    for key in counts:
        isolated_runtime.bindings = [
            binding.model_copy(update={"consumer_config_id": key, "binding_id": key})
        ]
        await state.apply_config(DeviceConfig(id=key, poll_interval_seconds=10))

    async def read(*, binding_id, cursor, **kwargs):
        counts[binding_id] += 1
        if binding_id == "failed":
            raise CoreUnavailableError(
                operation="source_telemetry_read",
                url="http://offline",
                message="lost",
                retryable=True,
            )
        n = counts[binding_id]
        page = _page("stuck" if binding_id == "stalled" else str(n), [20], start=1)
        page.points[0] = page.points[0].model_copy(update={"event_id": str(n)})
        return page.model_copy(update={"binding_id": binding_id, "has_more": True})

    monkeypatch.setattr(isolated_runtime, "read_telemetry", read)
    assert (await state.refresh_config("fast"))["has_more"] and counts["fast"] == 1
    sleep = asyncio.sleep
    ticks = []

    async def advance(delay):
        assert delay > 0
        ticks.append(delay)
        assert len(ticks) <= 40
        clock[0] += delay
        for _ in range(5):
            await sleep(0)
        if clock[0] >= 104:
            raise asyncio.CancelledError

    monkeypatch.setattr(state.asyncio, "sleep", advance)
    with pytest.raises(asyncio.CancelledError):
        await state.poll_sources()
    assert counts["failed"] == 1 and counts["stalled"] == 2
    assert all(2 <= counts[k] <= 8 for k in ("fast", "other", "last"))
    # Failures are scheduled from completion, not the beginning of a read.
    for key in ("failed", "stalled"):
        clock[0] = state.runtime_data.next_poll_at[key]
        await state.refresh_config(key)
        assert state.runtime_data.next_poll_at[key] == clock[0] + 20


@pytest.mark.anyio
async def test_pending_disconnect_survives_failure_until_positive_reconnect(isolated_runtime):
    await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    offline = _page("offline", [0]).model_copy(update={"has_more": True})
    offline.points[0] = offline.points[0].model_copy(update={"metric": "connected"})
    isolated_runtime.pages.extend(
        [
            offline,
            CoreUnavailableError(
                operation="source_telemetry_read",
                url="http://offline",
                message="lost",
                retryable=True,
            ),
            _page("end", []),
            _page("power-only", [20, 30], start=1),
        ]
    )
    while isolated_runtime.pages:
        result = await state.refresh_config("config-1")
        assert not result["observed"] and not result["cycle_active"]


@pytest.mark.anyio
async def test_cached_state_expires_without_another_poll(
    isolated_runtime, provisioned, monkeypatch
):
    await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    isolated_runtime.pages.append(_page("sample", [26], start=6))
    await state.refresh_config("config-1")
    monkeypatch.setattr(state, "_now", lambda: NOW + timedelta(seconds=61))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", headers=provisioned
    ) as c:
        entry = (await c.get("/state")).json()["entries"]["config-1"]
        assert entry["latest_state"]["stale"] and not entry["latest_state"]["connected"]
        assert entry["latest_state"]["power_w"] == 26 and entry["last_updated"] == NOW.isoformat()
        assert isolated_runtime.cursors == [None]


@pytest.mark.anyio
async def test_populated_v1_without_device_scope_is_preserved_not_adopted(
    isolated_runtime, tmp_path, monkeypatch
):
    path = tmp_path / "legacy.db"
    db = sqlite3.connect(path)
    with db:
        db.executescript("""
            CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY);
            INSERT INTO schema_migrations VALUES (1);
            CREATE TABLE cycle_states(config_id TEXT PRIMARY KEY,binding_id TEXT,next_cursor TEXT,payload TEXT);
            CREATE TABLE processed_events(config_id TEXT,event_id TEXT,PRIMARY KEY(config_id,event_id));
            INSERT INTO cycle_states VALUES('config-1','binding-1','saved','{"lifetime_cycle_count":9}');
            INSERT INTO processed_events VALUES('config-1','event-1');
        """)
    db.close()
    legacy = CycleStore(path)
    monkeypatch.setattr(state, "store", legacy)
    with pytest.raises(HTTPException, match="source_ownership_unknown"):
        await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    saved = legacy.load("config-1")
    assert saved.next_cursor == "saved" and saved.lifetime_cycle_count == 9
    assert legacy.processed("config-1", "event-1") and not state.registry.ids()


@pytest.mark.anyio
async def test_late_and_duplicate_source_times_do_not_debounce(isolated_runtime):
    await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    page = _page("mixed", [20], start=4)
    page.points.append(page.points[0].model_copy(update={"event_id": "duplicate"}))
    isolated_runtime.pages.extend(
        [page, _page("late", [25, 35], start=1), _page("new", [50], start=5)]
    )
    assert not (await state.refresh_config("config-1"))["cycle_active"]
    late = await state.refresh_config("config-1")
    assert not late["cycle_active"] and late["power_w"] == 20
    assert (await state.refresh_config("config-1"))["cycle_active"]


@pytest.mark.anyio
async def test_provisioned_read_rejects_mismatched_binding_without_consuming_cursor(
    isolated_runtime,
    monkeypatch,
):
    monkeypatch.setenv("PIPHI_ALLOW_UNAUTHENTICATED", "false")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "offline-fixture")
    monkeypatch.setattr(state.runtime.auth, "internal_token", "")
    binding = isolated_runtime.bindings[0]
    pages = [
        _page("first", [21], start=1),
        _page("wrong", [35], start=2).model_copy(update={"canonical_device_id": "another"}),
        _page("second", [35], start=2),
    ]
    cursors = []

    def core(request):
        assert request.headers["X-Container-Id"] == "container-1"
        assert request.headers["X-PiPhi-Integration-Token"] == "offline-fixture"
        if request.url.path.endswith("/configs/config-1"):
            return httpx.Response(200, json={"bindings": [binding.model_dump()]})
        assert request.url.path.endswith("/binding-1/telemetry")
        cursors.append(request.url.params.get("cursor"))
        return httpx.Response(200, json=pages.pop(0).model_dump(mode="json"))

    process = state.runtime.process_state
    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        monkeypatch.setattr(process, "core_http_client", client)
        monkeypatch.setattr(state, "source_client", SourceTelemetryClient(process_state=process))
        await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
        first = await state.refresh_config("config-1")
        wrong = await state.refresh_config("config-1")
        assert wrong["stale"] and wrong["power_w"] == 21
        snapshot = state.registry.state_snapshots["config-1"]
        assert snapshot["last_updated"] == first["last_sample_at"]
        assert not (await state.refresh_config("config-1"))["cycle_active"]
        assert cursors == [None, "first", "first"]


@pytest.mark.anyio
async def test_configuration_requires_one_matching_binding(
    isolated_runtime: FakeSourceClient,
) -> None:
    isolated_runtime.bindings = []
    with pytest.raises(HTTPException, match="source_binding_missing"):
        await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))

    binding = SourceBinding(
        binding_id="binding-2",
        binding_key="appliance_power",
        consumer_config_id="config-1",
        source_identity_id="source-2",
        canonical_device_id="device-2",
        source_status="active",
        stale_after_seconds=60,
    )
    isolated_runtime.bindings = [binding, binding.model_copy(update={"binding_id": "binding-3"})]
    with pytest.raises(HTTPException, match="source_binding_ambiguous"):
        await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
    isolated_runtime.bindings = [binding.model_copy(update={"consumer_config_id": "other"})]
    with pytest.raises(HTTPException, match="source_binding_missing"):
        await state.apply_config(DeviceConfig(id="config-1", container_id="container-1"))
