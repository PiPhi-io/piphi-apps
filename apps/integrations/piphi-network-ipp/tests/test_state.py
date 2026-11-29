from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from pyipp import IPPConnectionError

from piphi_network_ipp import state
from piphi_network_ipp.persistence import RuntimeStore
from piphi_network_ipp.schemas import DeviceConfig

from .helpers import FakeClient, ipp_fixture, snapshot


@pytest.mark.anyio
async def test_optional_attribute_matrix_negotiates_capabilities(monkeypatch: pytest.MonkeyPatch) -> None:
    sparse = snapshot(
        markers=(),
        counters={"pages_completed": None, "impressions_completed": 12, "media_sheets_completed": None, "monochrome_impressions_completed": None, "color_impressions_completed": None},
        supported_counters=("impressions_completed",),
    )
    monkeypatch.setattr(state, "client_factory", lambda _config: FakeClient([sparse]))
    await state.apply_config(DeviceConfig(id="sparse", uri="ipp://printer.local:631/ipp/print"))
    capabilities = state.registry.get("sparse")["supported_capabilities"]
    assert "impressions_completed" in capabilities
    assert "pages_completed" not in capabilities
    assert "markers" not in capabilities


@pytest.mark.anyio
async def test_transactional_reconfigure_preserves_old_session_and_uuid(monkeypatch: pytest.MonkeyPatch) -> None:
    old = FakeClient([ipp_fixture("full.json")])
    replacement = FakeClient([ipp_fixture("sparse-supported.json")])
    clients = iter((old, replacement))
    monkeypatch.setattr(state, "client_factory", lambda _config: next(clients))
    config = DeviceConfig(id="one", uri="ipp://printer.local:631/ipp/print")
    await state.apply_config(config)
    with pytest.raises(HTTPException, match="different printer UUID"):
        await state.apply_config(config.model_copy(update={"uri": "ipps://printer.local:631/ipp/print"}))
    assert state.registry.get("one")["client"] is old
    assert not old.closed
    assert replacement.closed


@pytest.mark.anyio
async def test_failed_persistence_rolls_back_reconfigure(monkeypatch: pytest.MonkeyPatch) -> None:
    old = FakeClient([snapshot()])
    new = FakeClient([snapshot()])
    clients = iter((old, new))
    monkeypatch.setattr(state, "client_factory", lambda _config: next(clients))
    config = DeviceConfig(id="one", uri="ipp://printer.local:631/ipp/print")
    await state.apply_config(config)
    monkeypatch.setattr(state, "_persist_with", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        await state.apply_config(config)
    assert state.registry.get("one")["client"] is old
    assert new.closed


@pytest.mark.anyio
async def test_stale_recovery_and_controlled_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeClient([snapshot(), IPPConnectionError("offline"), snapshot(state="printing")])
    monkeypatch.setattr(state, "client_factory", lambda _config: client)
    events: list[str] = []
    monkeypatch.setattr(state, "append_runtime_event", lambda event_type, *_args, **_kwargs: events.append(event_type) or {})
    start = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(state, "UTC_NOW", lambda: start)
    await state.apply_config(DeviceConfig(id="one", uri="ipp://printer.local:631/ipp/print", stale_after_seconds=60))
    monkeypatch.setattr(state, "UTC_NOW", lambda: start + timedelta(seconds=90))
    failed = await state.refresh_entry(state.registry.get("one"))
    assert failed["available"] is False and failed["stale"] is True
    assert failed["freshness_seconds"] == 90
    monkeypatch.setattr(state, "UTC_NOW", lambda: start + timedelta(seconds=120))
    recovered = await state.refresh_entry(state.registry.get("one"))
    assert recovered["available"] is True and recovered["stale"] is False
    assert events[-2:] == ["printer.recovered", "printer.state_changed"]


def test_restart_restores_private_config_and_stale_last_good(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    path = tmp_path / "state.json"
    monkeypatch.setenv("PIPHI_IPP_STATE_PATH", str(path))
    config = DeviceConfig(id="restored", uri="ipps://printer.local:631/ipp/print", username="user", password="canary")
    RuntimeStore(path).save({"restored": {"config": state._config_for_storage(config), "uuid": snapshot().uuid, "state": {"printer_state": "idle", "available": True, "stale": False}}})
    assert path.stat().st_mode & 0o077 == 0
    assert state.restore_persisted_state() == 1
    entry = state.registry.get("restored")
    assert entry["client"] is None
    restored = state.registry.state_snapshots["restored"]["state"]
    assert restored["available"] is False and restored["stale"] is True


@pytest.mark.anyio
async def test_poll_cycle_isolates_one_printers_unexpected_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = ipp_fixture("full.json")
    second = ipp_fixture("sparse-supported.json")
    clients = iter(
        (
            FakeClient([first, RuntimeError("unexpected fixture failure")]),
            FakeClient([second, replace(second, state="processing")]),
        )
    )
    monkeypatch.setattr(state, "client_factory", lambda _config: next(clients))
    await state.apply_config(DeviceConfig(id="failing", uri="ipp://first.local:631/ipp/print"))
    await state.apply_config(DeviceConfig(id="healthy", uri="ipp://second.local:631/ipp/print"))
    for entry in state.registry.entries.values():
        entry["next_poll_at"] = 0

    sleep_count = 0

    async def one_cycle(_seconds: float) -> None:
        nonlocal sleep_count
        sleep_count += 1
        if sleep_count > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(state.asyncio, "sleep", one_cycle)
    with pytest.raises(asyncio.CancelledError):
        await state.poll_printers()

    healthy = state.registry.state_snapshots["healthy"]["state"]
    failing = state.registry.state_snapshots["failing"]["state"]
    assert healthy["available"] is True
    assert healthy["printer_state"] == "processing"
    assert failing["available"] is False
    assert failing["failure_category"] == "RuntimeError"
