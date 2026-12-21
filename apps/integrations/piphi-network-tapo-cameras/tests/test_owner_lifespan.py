import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from fakes import FakeTapoClient

from piphi_network_tapo_cameras import lifecycle, state
from piphi_network_tapo_cameras.app import create_app
from piphi_network_tapo_cameras.schemas import DeviceConfig


@pytest.mark.anyio
@pytest.mark.parametrize("cancel", [False, True])
async def test_changed_owner_never_inherits_previous_devices(monkeypatch, cancel):
    app = create_app()
    monkeypatch.setattr(lifecycle, "fetch_authorized_snapshot", AsyncMock(return_value=None))
    monkeypatch.setattr(state, "schedule_telemetry_delivery", Mock())
    camera = FakeTapoClient()
    monkeypatch.setattr(state.runtime_data, "connector", AsyncMock(return_value=camera))
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner-a")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "token-a")
    stopping = asyncio.Event()
    release = asyncio.Event()

    async def poll():
        try:
            await asyncio.Event().wait()
        finally:
            stopping.set()
            await release.wait()

    monkeypatch.setattr(lifecycle, "poll_devices", poll)

    async def first_owner():
        async with lifecycle.lifespan(app):
            await asyncio.sleep(0)
            await state.apply_config(DeviceConfig(
                id="old", container_id="owner-a", host="192.0.2.1", username="a", password="old",
            ))
            assert state.registry.ids() == ["old"]
            state.runtime.set_current_generation(88)

    task = asyncio.create_task(first_owner())
    await asyncio.wait_for(stopping.wait(), 2)
    if cancel:
        task.cancel()
    release.set()
    result, = await asyncio.gather(task, return_exceptions=True)
    assert not state.registry.ids() and state.runtime.process_state.current_generation is None
    assert not state.runtime_data.configs and not state.runtime_data.clients and camera.closed
    assert not state.runtime.auth.internal_token
    monkeypatch.setenv("PIPHI_CONTAINER_ID", "owner-b")
    monkeypatch.setenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "token-b")
    async with lifecycle.lifespan(app):
        assert state.runtime.auth.resolve() == ("owner-b", "token-b")
        assert not state.registry.ids()
        assert not state.registry.recent_events and not state.registry.state_snapshots
        assert state.runtime.process_state.current_generation is None
        assert not state.runtime_data.configs and not state.runtime_data.locks
        assert not state.runtime_data.clients and camera.closed
    assert isinstance(result, asyncio.CancelledError) if cancel else result is None
    assert not state.runtime.auth.internal_token


@pytest.mark.anyio
async def test_cancelled_sdk_drain_does_not_leave_delivery_for_next_owner(monkeypatch):
    monkeypatch.setattr(lifecycle, "fetch_authorized_snapshot", AsyncMock(return_value=None))
    monkeypatch.setattr(
        "piphi_runtime_kit_python.runtime.lifespan.shutdown_background_tasks",
        AsyncMock(side_effect=asyncio.CancelledError),
    )
    pending = state.runtime.process_state.background_tasks
    with pytest.raises(asyncio.CancelledError):
        async with lifecycle.lifespan(create_app()):
            delivery = asyncio.create_task(asyncio.Event().wait())
            pending.add(delivery)
    try:
        assert delivery.cancelled() and delivery not in pending
    finally:
        pending.discard(delivery)
        delivery.cancel()
        await asyncio.gather(delivery, return_exceptions=True)
