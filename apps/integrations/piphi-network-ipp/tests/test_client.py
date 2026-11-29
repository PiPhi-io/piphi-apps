from __future__ import annotations

import socket

from aiohttp import web
import pytest
from pyipp import IPPParseError

from piphi_network_ipp import client as client_module
from piphi_network_ipp.client import IPPPrinterClient, PinnedResolver
from piphi_network_ipp.schemas import DeviceConfig

from .helpers import DEFAULT_IPP_ATTRIBUTES, ipp_response


@pytest.mark.anyio
async def test_connection_resolver_pins_initial_private_addresses_against_rebinding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    resolutions = iter(
        (
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 0))],
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.10", 0))],
        )
    )
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_args, **_kwargs: next(resolutions))

    addresses = client_module.validate_local_target("printer.local")
    pinned = PinnedResolver("printer.local", addresses)
    first = await pinned.resolve("printer.local", 631)

    assert [item["host"] for item in first] == ["192.168.1.20"]
    assert socket.getaddrinfo("printer.local", 631)[0][4][0] == "203.0.113.10"
    assert [item["host"] for item in await pinned.resolve("printer.local", 631)] == [
        "192.168.1.20"
    ]
    with pytest.raises(OSError, match="unexpected hostname"):
        await pinned.resolve("attacker.example", 631)


@pytest.mark.anyio
async def test_deterministic_fake_ipp_server_get_printer_attributes(monkeypatch: pytest.MonkeyPatch) -> None:
    requests: list[bytes] = []

    async def handler(request: web.Request) -> web.Response:
        requests.append(await request.read())
        assert request.headers["Content-Type"] == "application/ipp"
        assert request.headers["Authorization"].startswith("Basic ")
        return web.Response(body=ipp_response(DEFAULT_IPP_ATTRIBUTES), content_type="application/ipp")

    server = web.Application()
    server.router.add_post("/ipp/print", handler)
    runner = web.AppRunner(server)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setenv("PIPHI_IPP_ALLOW_LOOPBACK_FOR_TESTS", "true")
    client = IPPPrinterClient(DeviceConfig(id="fake", uri=f"ipp://127.0.0.1:{port}/ipp/print", username="user", password="secret"))
    try:
        result = await client.fetch()
        assert result.uuid == "cfe92100-67c4-11d4-a45f-f8d027761251"
        assert result.state == "idle"
        assert result.counters["pages_completed"] == 1234
        assert result.markers[0]["level_percent"] == 58
        assert requests and requests[0][2:4] == b"\x00\x0b"
    finally:
        await client.close()
        await runner.cleanup()


@pytest.mark.anyio
async def test_malformed_ipp_payload_is_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    async def handler(_request: web.Request) -> web.Response:
        return web.Response(body=b"not-ipp", content_type="application/ipp")

    server = web.Application()
    server.router.add_post("/ipp/print", handler)
    runner = web.AppRunner(server)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setenv("PIPHI_IPP_ALLOW_LOOPBACK_FOR_TESTS", "true")
    client = IPPPrinterClient(DeviceConfig(id="bad", uri=f"ipp://127.0.0.1:{port}/ipp/print"))
    try:
        with pytest.raises(IPPParseError):
            await client.fetch()
    finally:
        await client.close()
        await runner.cleanup()
