from __future__ import annotations

import asyncio

import pytest

from piphi_network_tuya import state, tuya
from piphi_network_tuya.schemas import TuyaDeviceConfig


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def isolated_runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(state, "device_sessions", {})
    monkeypatch.setattr(state, "poll_tasks", {})
    monkeypatch.setattr(state.registry, "entries", {})
    monkeypatch.setattr(state.registry, "state_snapshots", {})
    monkeypatch.setattr(state, "emit_runtime_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(state, "_schedule_latest_telemetry", lambda _entry: None)
    monkeypatch.setenv("PIPHI_TUYA_STATE_PATH", str(tmp_path / "last-good.json"))


def config(**updates):
    return TuyaDeviceConfig.model_validate(
        {
            "id": "cfg-status",
            "config_id": "cfg-status",
            "device_id": "cfg-status",
            "host": "192.0.2.10",
            "tuya_device_id": "fixture-device",
            "local_key": "fixture-working-key",
            **updates,
        }
    )


class Device:
    def __init__(self, response):
        self.response = response
        self.closed = False

    def status(self):
        return self.response

    def close(self):
        self.closed = True


@pytest.mark.anyio
@pytest.mark.parametrize("sleepy_device", [False, True])
@pytest.mark.parametrize(
    "response",
    [
        {"Error": "Check device key or version", "Err": "914", "Payload": None},
        {"Error": "failed", "dps": {"1": True}},
        {"Err": "904", "dps": {"1": True}},
        {"success": False, "result": {"dps": {"1": True}}},
        {"result": {"Error": "failed", "dps": {"1": True}}},
        None,
        {},
        {"dps": None},
        {"dps": []},
        {"result": {"dps": "unusable"}},
    ],
)
async def test_vendor_error_status_rejects_candidate_and_preserves_working_session(
    monkeypatch, isolated_runtime, response, sleepy_device
):
    working_config = config(sleepy_device=sleepy_device)
    entry = state.make_entry(working_config)
    state.registry.set("cfg-status", entry)
    working_device = Device({"dps": {"1": True}})
    working_session = state.TuyaDeviceSession(working_device, asyncio.Lock())
    state.device_sessions["cfg-status"] = working_session
    await state.refresh_entry(entry)
    before_state = dict(state.registry.state_snapshots["cfg-status"]["state"])
    candidate = Device(response)
    monkeypatch.setattr(state, "open_persistent_device", lambda _config: candidate)

    with pytest.raises(tuya.TuyaClientError):
        await state.apply_config(
            config(local_key="fixture-rotated-key", sleepy_device=sleepy_device)
        )

    assert state.registry.get("cfg-status") is entry
    assert entry["config"]["local_key"] == working_config.local_key
    assert state.device_sessions["cfg-status"] is working_session
    assert state.registry.state_snapshots["cfg-status"]["state"] == before_state
    assert not working_device.closed
    assert candidate.closed


@pytest.mark.anyio
async def test_none_status_does_not_mark_device_available(
    monkeypatch, isolated_runtime
):
    entry = state.make_entry(config())
    state.registry.set("cfg-status", entry)
    monkeypatch.setattr(state, "open_persistent_device", lambda _config: Device(None))

    result = await state.refresh_entry(entry)

    assert result["connected"] is False
    assert result["availability"] == "unavailable"
    assert entry["runtime_status"]["last_success_at"] is None


@pytest.mark.anyio
@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("sleepy_device", [False, True])
async def test_explicit_empty_dps_is_valid_only_for_sleepy_device(
    nested, sleepy_device
):
    response = {"dps": {}}
    if nested:
        response = {"result": response}
    if not sleepy_device:
        with pytest.raises(tuya.TuyaClientError, match="usable DPS"):
            await tuya.read_device_status(config(), device=Device(response))
        return
    snapshot = await tuya.read_device_status(
        config(sleepy_device=True), device=Device(response)
    )
    assert snapshot.metrics["connected"] is True
    assert snapshot.metrics["dp_count"] == 0


@pytest.mark.anyio
@pytest.mark.parametrize("shutdown", [False, True], ids=["deconfigure", "shutdown"])
async def test_reconfigure_old_poll_callback_preserves_replacement_tracking(
    monkeypatch, isolated_runtime, shutdown
):
    monkeypatch.setattr(
        state, "open_persistent_device", lambda _config: Device({"dps": {"1": True}})
    )
    tasks = []
    try:
        await state.apply_config(config())
        old_task = state.poll_tasks["cfg-status"]
        tasks.append(old_task)
        await asyncio.sleep(0)
        await state.apply_config(config(local_key="fixture-rotated-key"))
        replacement = state.poll_tasks["cfg-status"]
        tasks.append(replacement)
        assert replacement is not old_task
        await asyncio.gather(old_task, return_exceptions=True)
        # Drain the old task's completion callbacks without wall-clock sleeps.
        await asyncio.sleep(0)
        assert state.poll_tasks.get("cfg-status") is replacement
        assert not replacement.done()

        if shutdown:
            await state.shutdown_runtime_resources()
        else:
            assert await state.remove_config("cfg-status")
            await asyncio.gather(replacement, return_exceptions=True)
            await asyncio.sleep(0)
        assert replacement.cancelled()
        assert "cfg-status" not in state.poll_tasks
        assert "cfg-status" not in state.device_sessions
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await state.shutdown_runtime_resources()
