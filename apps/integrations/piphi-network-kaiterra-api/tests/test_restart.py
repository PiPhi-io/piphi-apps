from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_kaiterra_api import lifecycle, state
from piphi_network_kaiterra_api.kaiterra import KaiterraDeviceMetadata, KaiterraReading
from piphi_network_kaiterra_api.schemas import DeviceConfig


@pytest.mark.anyio
@pytest.mark.parametrize("alias", ["container-test", "other", None])
async def test_startup_rehydrates_core_managed_configs(monkeypatch, tmp_path, alias) -> None:
    monkeypatch.setenv("PIPHI_CONFIG_SNAPSHOT_PATH", str(tmp_path / "absent.json"))
    apply = AsyncMock()
    monkeypatch.setattr(type(state.config_sync), "apply_snapshot", apply)

    def core(request):
        assert request.headers["X-Container-Id"] == request.url.params["container_id"] == "container-test"
        assert request.headers["X-PiPhi-Integration-Token"] == "token-test"
        return httpx.Response(200, json=[{"config_data": {
            "id": "fixture", "container_id": "container-test", "containerId": alias,
            "device_udid": "46048117-86a7-488e-9c58-708f3470ee11", "api_key": "fixture",
        }}])

    async with httpx.AsyncClient(transport=httpx.MockTransport(core)) as client:
        await lifecycle.startup_sync(state.runtime, client)
    if alias != "container-test":
        apply.assert_not_awaited()
        return
    apply.assert_awaited_once()
    assert isinstance(apply.await_args.kwargs["snapshot"].configs[0], DeviceConfig)
    assert apply.await_args.kwargs["apply_config"] is state.apply_config


@pytest.mark.anyio
@pytest.mark.parametrize("cancel", [True, False])
async def test_restore_owns_clients_and_pollers_until_exit(monkeypatch, cancel):
    clients = []
    tasks = []
    pending = asyncio.Event()

    async def core(self, url, **kwargs):
        return httpx.Response(200, json=[{"config_data": {
            "id": str(i), "container_id": "container-test", "api_key": "fixture",
            "device_udid": f"46048117-86a7-488e-9c58-708f3470ee1{i}",
        }} for i in (1, 2)])

    class Provider:
        def __init__(self, **kwargs):
            clients.append(self)
            self.close = AsyncMock()

        async def latest_reading(self, udid):
            if cancel and len(clients) == 2:
                tasks.extend(state.runtime_data.poll_tasks.values())
                pending.set()
                await asyncio.Future()
            now = datetime.now(UTC)
            return KaiterraReading(metrics={"temperature_c": 20}, units={"temperature_c": "C"},
                                   latest_timestamp=now.isoformat(), latency_ms=1, observed_at=now,
                                   metric_times={"temperature_c": now})

        async def device_metadata(self, udid):
            return KaiterraDeviceMetadata("Office", "SE-100", "1.0")

    monkeypatch.setattr(httpx.AsyncClient, "get", core)
    monkeypatch.setattr(state.runtime_data, "client_factory", Provider)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kw: None)
    shutdown = AsyncMock(wraps=state.shutdown)
    monkeypatch.setattr(lifecycle, "shutdown", shutdown)

    async def run():
        async with lifecycle.lifespan(None):
            assert not cancel
            tasks.extend(state.runtime_data.poll_tasks.values())

    worker = asyncio.create_task(run())
    try:
        if cancel:
            await asyncio.wait_for(pending.wait(), 3)
            worker.cancel()
            with pytest.raises(asyncio.CancelledError):
                await worker
        else:
            await asyncio.wait_for(worker, 3)
        assert [client.close.await_count for client in clients] == [1, 1]
        shutdown.assert_awaited_once()
        assert len(tasks) == (1 if cancel else 2) and all(t.cancelled() for t in tasks)
        assert not state.runtime_data.clients and not state.runtime_data.poll_tasks
        assert not state.runtime_data.configs and not state.registry.ids()
        assert state.runtime.process_state.core_http_client is None
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await state.shutdown()
