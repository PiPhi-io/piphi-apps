import asyncio

import httpx
import pytest

from piphi_network_mikrotik_router import routeros


class SlowStream(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.closed = asyncio.Event()

    async def __aiter__(self):
        self.started.set()
        while True:
            await asyncio.sleep(0.01)
            yield b" "

    async def aclose(self) -> None:
        self.closed.set()


@pytest.mark.anyio
async def test_poll_deadline_bounds_dribbling_response(monkeypatch) -> None:
    monkeypatch.setattr(routeros, "POLL_TIMEOUT_SECONDS", 0.04)
    stream = SlowStream()

    def handler(request):
        if request.url.path.endswith("/resource"):
            return httpx.Response(200, stream=stream)
        return httpx.Response(200, json={"software-id": "fixture-id"})

    with pytest.raises(routeros.RouterOSError, match="connection_timeout") as error:
        await asyncio.wait_for(
            routeros.fetch_resources(
                "router.test",
                "monitor",
                "fixture",
                transport=httpx.MockTransport(handler),
            ),
            timeout=0.5,
        )
    assert error.value.retryable is True
    assert stream.closed.is_set()


@pytest.mark.anyio
async def test_poll_deadline_includes_concurrency_queue(monkeypatch) -> None:
    monkeypatch.setattr(routeros, "POLL_TIMEOUT_SECONDS", 0.04)
    monkeypatch.setattr(routeros, "_GLOBAL_ENDPOINT_SLOTS", asyncio.Semaphore(0))
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={})

    with pytest.raises(routeros.RouterOSError, match="connection_timeout"):
        await asyncio.wait_for(
            routeros.fetch_resources(
                "router.test",
                "monitor",
                "fixture",
                transport=httpx.MockTransport(handler),
            ),
            timeout=0.5,
        )
    assert requests == []


@pytest.mark.anyio
async def test_failed_endpoint_closes_sibling_before_returning() -> None:
    stream = SlowStream()

    async def handler(request):
        if request.url.path.endswith("/resource"):
            return httpx.Response(200, stream=stream)
        await stream.started.wait()
        return httpx.Response(403)

    try:
        with pytest.raises(routeros.RouterOSError, match="permission_denied"):
            await routeros.fetch_resources(
                "router.test",
                "monitor",
                "fixture",
                transport=httpx.MockTransport(handler),
            )
        assert stream.closed.is_set()
    finally:
        # Clean up the pre-fix orphan without touching unrelated runtime tasks.
        pending = [
            task
            for task in asyncio.all_tasks()
            if task is not asyncio.current_task()
            and task.get_coro().__qualname__ == "_bounded_json"
        ]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.mark.anyio
async def test_cancellation_closes_both_endpoint_streams() -> None:
    streams = [SlowStream(), SlowStream()]

    def handler(request):
        index = 0 if request.url.path.endswith("/resource") else 1
        return httpx.Response(200, stream=streams[index])

    task = asyncio.create_task(
        routeros.fetch_resources(
            "router.test", "monitor", "fixture", transport=httpx.MockTransport(handler)
        )
    )
    await asyncio.wait_for(
        asyncio.gather(*(stream.started.wait() for stream in streams)), timeout=0.5
    )
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert all(stream.closed.is_set() for stream in streams)
