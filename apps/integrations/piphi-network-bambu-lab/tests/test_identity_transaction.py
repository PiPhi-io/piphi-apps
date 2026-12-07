from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from piphi_network_bambu_lab import state
from piphi_network_bambu_lab.schemas import DeviceConfig


@pytest.fixture(autouse=True)
def isolated_config_lock(monkeypatch):
    # Contended asyncio locks bind to a loop; each test runs its own loop.
    monkeypatch.setattr(state.runtime_data, "config_lock", asyncio.Lock())
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **_kwargs: None)


def printer(config_id: str, serial: str = "ABC123456") -> DeviceConfig:
    return DeviceConfig.model_validate(
        {
            "id": config_id,
            "host": "192.168.1.50",
            "serial": serial,
            "model": "P1S",
            "access_code": "fixture-code",
            "developer_mode_acknowledged": True,
        }
    )


@pytest.mark.anyio
async def test_duplicate_serial_rejected_before_mqtt_start(mock_mqtt, monkeypatch) -> None:
    started = []
    original_start = mock_mqtt.start

    def start(session):
        started.append(session)
        original_start(session)

    monkeypatch.setattr(mock_mqtt, "start", start)
    await state.apply_config(printer("first"))
    working_session = state._sessions["first"]
    working_entry = state.registry.get("first")
    with pytest.raises(HTTPException) as error:
        await state.apply_config(printer("duplicate"))
    assert error.value.status_code == 409
    assert error.value.detail == {"error": "device_already_configured"}
    assert started == [working_session]
    assert state._sessions["first"] is working_session
    assert state.registry.get("first") is working_entry
    assert not working_session.stopped


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("config_id", "serial", "expected_error"),
    [
        ("duplicate", "ABC123456", "device_already_configured"),
        ("first", "DIFFERENT123", "device_identity_mismatch"),
    ],
)
async def test_concurrent_duplicate_serial_waits_for_identity_transaction(
    mock_mqtt, monkeypatch, config_id, serial, expected_error
) -> None:
    ready = asyncio.Event()
    release = asyncio.Event()
    second_entered = asyncio.Event()
    started = []
    original_start = mock_mqtt.start

    def start(session):
        started.append(session)
        original_start(session)

    async def wait_ready(session):
        ready.set()
        await release.wait()

    async def duplicate():
        second_entered.set()
        await state.apply_config(printer(config_id, serial))

    monkeypatch.setattr(mock_mqtt, "start", start)
    monkeypatch.setattr(mock_mqtt, "wait_ready", wait_ready)
    first = asyncio.create_task(state.apply_config(printer("first")))
    second = None
    try:
        await asyncio.wait_for(ready.wait(), timeout=1)
        second = asyncio.create_task(duplicate())
        await asyncio.wait_for(second_entered.wait(), timeout=1)
        assert len(started) == 1
        release.set()
        await asyncio.wait_for(first, timeout=1)
        with pytest.raises(HTTPException) as error:
            await asyncio.wait_for(second, timeout=1)
        assert error.value.detail == {"error": expected_error}
        assert started == [state._sessions["first"]]
    finally:
        release.set()
        for task in (first, second):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(task for task in (first, second) if task is not None), return_exceptions=True
        )


@pytest.mark.anyio
async def test_reconfigure_identity_mismatch_rejected_before_mqtt_start(
    mock_mqtt, monkeypatch
) -> None:
    await state.apply_config(printer("first"))
    working_session = state._sessions["first"]

    def unexpected_start(session):
        pytest.fail("identity mismatch must be rejected before starting MQTT")

    monkeypatch.setattr(mock_mqtt, "start", unexpected_start)
    with pytest.raises(HTTPException) as error:
        await state.apply_config(printer("first", serial="DIFFERENT123"))
    assert error.value.detail == {"error": "device_identity_mismatch"}
    assert state._sessions["first"] is working_session
    assert not working_session.stopped


@pytest.mark.anyio
@pytest.mark.parametrize("cancel", [False, True], ids=["failure", "cancellation"])
async def test_reconfigure_failure_releases_identity_and_preserves_working_state(
    mock_mqtt, monkeypatch, cancel
) -> None:
    config = printer("first")
    await state.apply_config(config)
    await state.record_report(config.id, {"print": {"command": "push_status", "mc_percent": 44}})
    working_session = state._sessions[config.id]
    working_entry = state.registry.get(config.id)
    working_state = state.current_state(config.id)
    ready = asyncio.Event()
    original_wait_ready = mock_mqtt.wait_ready

    async def wait_ready(session):
        ready.set()
        if cancel:
            await asyncio.Event().wait()
        raise ConnectionError("fixture setup failure")

    monkeypatch.setattr(mock_mqtt, "wait_ready", wait_ready)
    replacement = asyncio.create_task(
        state.apply_config(config.model_copy(update={"alias": "replacement"}))
    )
    await asyncio.wait_for(ready.wait(), timeout=1)
    if cancel:
        replacement.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else ConnectionError):
        await replacement
    assert mock_mqtt.instances[-1].stopped
    assert state._sessions[config.id] is working_session
    assert state.registry.get(config.id) is working_entry
    assert state.current_state(config.id) == working_state
    assert state.runtime_data.configs[config.id] is config
    assert not working_session.stopped
    monkeypatch.setattr(mock_mqtt, "wait_ready", original_wait_ready)
    await asyncio.wait_for(state.apply_config(config), timeout=1)
    assert working_session.stopped


@pytest.mark.anyio
async def test_cancelled_initial_config_releases_printer_identity(mock_mqtt, monkeypatch) -> None:
    ready = asyncio.Event()
    original_wait_ready = mock_mqtt.wait_ready

    async def wait_ready(session):
        ready.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(mock_mqtt, "wait_ready", wait_ready)
    pending = asyncio.create_task(state.apply_config(printer("first")))
    await asyncio.wait_for(ready.wait(), timeout=1)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert mock_mqtt.instances[-1].stopped
    assert state.registry.get("first") is None
    monkeypatch.setattr(mock_mqtt, "wait_ready", original_wait_ready)
    await asyncio.wait_for(state.apply_config(printer("replacement")), timeout=1)
    assert state.registry.get("replacement") is not None
