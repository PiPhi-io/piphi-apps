from __future__ import annotations

import asyncio
import gzip
import socket
import time

import httpx
import pytest

from piphi_network_sonoff_lan import diy, state
from piphi_network_sonoff_lan.schemas import DeviceConfig


@pytest.mark.anyio
async def test_dns_failure_marks_unavailable_and_polling_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failing = state.make_entry(
        DeviceConfig(id="dns-failing", host="offline.local", diy_device_id="100000140e")
    )
    healthy = state.make_entry(
        DeviceConfig(id="dns-healthy", host="healthy.local", diy_device_id="100000140f")
    )
    for entry in (failing, healthy):
        state.registry.set(entry["config_id"], entry)
    lookups = 0
    sleeps = 0

    async def resolve(name, port, **kwargs):
        nonlocal lookups
        if name == "offline.local":
            lookups += 1
            if lookups == 1:
                raise socket.gaierror(socket.EAI_AGAIN, "temporary DNS failure")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", port))]

    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"error": 0, "data": {"switch": "on"}})
    )

    async def read(host, device_id):
        return await diy.read_switch_state(host, device_id, transport=transport)

    async def next_poll(delay):
        nonlocal sleeps
        sleeps += 1
        if sleeps == 2:
            assert failing["status"] == "unavailable"
            assert failing["consecutive_failures"] == 1
            assert failing["next_poll_at"] > time.monotonic()
            assert healthy["status"] == "available"
            failing["next_poll_at"] = 0
        elif sleeps == 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    monkeypatch.setattr(state, "read_switch_state", read)
    monkeypatch.setattr(state, "schedule_telemetry_delivery", lambda **kwargs: None)
    monkeypatch.setattr(state.asyncio, "sleep", next_poll)
    try:
        with pytest.raises(asyncio.CancelledError):
            await state.poll_diy_devices()
        assert lookups == 2
        assert failing["status"] == "available"
        assert failing["consecutive_failures"] == 0
    finally:
        for entry in (failing, healthy):
            await state.remove_config(entry["config_id"])


@pytest.mark.anyio
@pytest.mark.parametrize(
    "case",
    [
        "body-limit",
        "gzip-body-limit",
        "resolution-deadline",
        "request-deadline",
        "body-deadline",
        "cumulative",
    ],
)
async def test_diy_info_read_enforces_body_limit_and_total_deadline(
    monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    monkeypatch.setattr(diy, "INFO_RESPONSE_MAX_BYTES", 1024)
    monkeypatch.setattr(diy, "INFO_READ_DEADLINE_SECONDS", 0.1)
    closed = False
    requested = False

    async def resolve(name, port, **kwargs):
        if case == "resolution-deadline":
            await asyncio.sleep(0.15)
        elif case == "cumulative":
            await asyncio.sleep(0.06)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.50", port))]

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            if case in {"body-limit", "gzip-body-limit"}:
                # Encoded size is small; the limit must apply after decoding.
                payload = b'{"error":0,"data":{"switch":"on"},"padding":"' + b"x" * 1025 + b'"}'
                encoded = gzip.compress(payload) if case == "gzip-body-limit" else payload
                yield encoded[: len(encoded) // 2]
                yield encoded[len(encoded) // 2 :]
                raise AssertionError("Oversized response must not be drained")
            else:
                yield b'{"error":0,'
                if case == "body-deadline":
                    await asyncio.sleep(0.15)
                yield b'"data":{"switch":"on"}}'

        async def aclose(self):
            nonlocal closed
            closed = True

    async def respond(request):
        nonlocal requested
        requested = True
        if case == "request-deadline":
            await asyncio.sleep(0.15)
        elif case == "cumulative":
            await asyncio.sleep(0.06)
        headers = {"Content-Encoding": "gzip"} if case == "gzip-body-limit" else {}
        return httpx.Response(200, headers=headers, stream=Body())

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    oversized = case in {"body-limit", "gzip-body-limit"}
    expected = ValueError if oversized else TimeoutError
    with pytest.raises(expected, match="too large" if oversized else None):
        await diy.read_switch_state(
            "switch.local", "100000140e", transport=httpx.MockTransport(respond)
        )
    if case in {"body-limit", "gzip-body-limit", "body-deadline"}:
        assert closed
    if case == "resolution-deadline":
        assert not requested


@pytest.mark.anyio
@pytest.mark.parametrize("compressed", [False, True])
async def test_diy_info_accepts_valid_response_at_decoded_size_limit(
    monkeypatch: pytest.MonkeyPatch, compressed: bool
) -> None:
    payload = b'{"error":0,"data":{"switch":"off"}}'
    monkeypatch.setattr(diy, "INFO_RESPONSE_MAX_BYTES", len(payload))

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            encoded = gzip.compress(payload) if compressed else payload
            for offset in range(0, len(encoded), 5):
                yield encoded[offset : offset + 5]

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip"} if compressed else {},
            stream=Body(),
        )
    )
    assert await diy.read_switch_state("127.0.0.1", "100000140e", transport=transport) is False


@pytest.mark.anyio
async def test_diy_read_cancellation_closes_stream_and_propagates() -> None:
    started = asyncio.Event()
    closed = False

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            started.set()
            await asyncio.Event().wait()
            yield b""

        async def aclose(self):
            nonlocal closed
            closed = True

    transport = httpx.MockTransport(lambda request: httpx.Response(200, stream=Body()))
    task = asyncio.create_task(
        diy.read_switch_state("127.0.0.1", "100000140e", transport=transport)
    )
    try:
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
