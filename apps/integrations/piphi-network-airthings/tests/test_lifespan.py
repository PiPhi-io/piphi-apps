import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import httpx
import pytest

from piphi_network_airthings import lifespan, runtime
from piphi_network_airthings.app import app


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_restore", [True, False], ids=["cancel-restore", "ordinary"])
async def test_app_lifespan_releases_restored_devices_once(
    monkeypatch, fake_cloud_client, cancel_restore,
):
    rows = []
    for serial in ("2930046980", "2930046981"):
        fake_cloud_client.devices[serial] = {"serialNumber": serial, "name": "Test"}
        fake_cloud_client.samples[serial] = {
            "data": {"recorded": datetime.now(UTC).isoformat(), "temp": 22.0}
        }
        rows.append({"config_id": serial, "config_data": {
            "id": serial, "serial_number": serial, "client_id": "fixture",
            "client_secret": "fixture", "account_id": "fixture",
        }})

    async def core(_client, request, **kwargs):
        return httpx.Response(200, json=rows if request.method == "GET" else {}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", core)
    provider = fake_cloud_client._http_client
    close = AsyncMock(wraps=provider.aclose)
    monkeypatch.setattr(fake_cloud_client, "aclose", close)
    shutdown = AsyncMock(wraps=lifespan.shutdown_sync)
    monkeypatch.setattr(lifespan, "shutdown_sync", shutdown)
    second_read = asyncio.Event()
    release = asyncio.Event()
    latest = fake_cloud_client.latest_sample

    async def read(**kwargs):
        if kwargs["serial_number"] == "2930046981":
            second_read.set()
            await release.wait()
        return await latest(**kwargs)

    monkeypatch.setattr(fake_cloud_client, "latest_sample", read)
    ready = asyncio.Event()

    async def serve():
        async with app.router.lifespan_context(app):
            ready.set()
            assert len(runtime.poll_tasks) == 2

    task = asyncio.create_task(serve())
    try:
        await asyncio.wait_for(second_read.wait(), timeout=3)
        first = runtime.poll_tasks["2930046980"]
        process = runtime.runtime.process_state
        core_client = process.core_http_client
        assert first in process.background_tasks and not first.done()
        assert not provider.is_closed and not ready.is_set()
        if cancel_restore:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=8)
            assert task.cancelled() and not ready.is_set()
        else:
            release.set()
            await asyncio.wait_for(task, timeout=8)
            assert ready.is_set()
        assert core_client.is_closed and process.core_http_client is None
        assert (len(runtime.poll_tasks), first.done(), provider.is_closed, shutdown.await_count) == (
            0, True, True, 1,
        )
        close.assert_awaited_once()
        assert not process.background_tasks and not runtime.registry.ids()
        assert runtime.runtime_secrets.get("2930046980") is None
        assert not runtime.runtime.auth.internal_token
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if not provider.is_closed:
            await provider.aclose()
