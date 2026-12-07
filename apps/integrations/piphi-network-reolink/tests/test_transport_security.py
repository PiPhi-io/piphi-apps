from __future__ import annotations

import asyncio
import ssl
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from yarl import URL

from piphi_network_reolink import reolink_client
from piphi_network_reolink.reolink_client import ReolinkClient, ReolinkSetupError
from piphi_network_reolink.security import SecurityPolicyError, validate_local_host


@pytest.mark.parametrize("host", ["::ffff:127.0.0.1", "::ffff:169.254.169.254", "::ffff:0.0.0.0"])
def test_ipv4_mapped_forbidden_addresses_do_not_bypass_lan_policy(host):
    with pytest.raises(SecurityPolicyError, match="ssrf_target_denied"):
        validate_local_host(host)


def test_ipv4_mapped_lan_address_is_canonicalized_before_sdk_transport():
    assert validate_local_host("::ffff:192.168.1.20") == ("192.168.1.20",)


@pytest.fixture
def sdk_without_network(monkeypatch):
    from reolink_aio.api import Host

    observed = []

    async def host_data(upstream):
        observed.append(upstream)

    async def no_io(_upstream):
        pass

    monkeypatch.setattr(reolink_client, "validate_local_host", lambda _host: ("192.168.1.20",))
    monkeypatch.setattr(Host, "get_host_data", host_data)
    monkeypatch.setattr(Host, "get_states", no_io)
    monkeypatch.setattr(Host, "logout", no_io)
    monkeypatch.setattr(ReolinkClient, "snapshot", lambda _self: {"hardware_id": "fixture"})
    return observed


def request_for(upstream, url=None, **kwargs):
    return upstream._aiohttp_session._request_class(
        "POST",
        URL(url or upstream._url),
        loop=asyncio.get_running_loop(),
        **kwargs,
    )


async def close_fixture(client, upstream):
    try:
        await client.close()
    finally:
        # Baseline SDK sessions are externally observed only to prevent leaks
        # when a regression fails before the adapter learns session ownership.
        await upstream._aiohttp_session.close()


@pytest.mark.anyio
async def test_default_https_verifies_logical_hostname_on_pinned_ip(sdk_without_network):
    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    upstream = sdk_without_network[0]
    try:
        assert upstream._use_https is True
        assert upstream.host == "192.168.1.20"
        request = request_for(upstream)
        assert request.url.host == "192.168.1.20"
        assert request.headers["Host"] == "camera.lan"
        assert request.server_hostname == "camera.lan"
        assert isinstance(request.ssl, ssl.SSLContext)
        assert request.ssl.check_hostname is True
        assert request.ssl.verify_mode == ssl.CERT_REQUIRED
    finally:
        await close_fixture(client, upstream)


@pytest.mark.anyio
async def test_explicit_http_is_pinned_without_changing_configured_host(sdk_without_network):
    client = await ReolinkClient.connect(
        host="camera.lan", username="fixture", password="fixture", use_https=False
    )
    upstream = sdk_without_network[0]
    try:
        assert upstream.host == "192.168.1.20"
        request = request_for(upstream)
        assert request.url.scheme == "http"
        assert request.headers["Host"] == "camera.lan"
    finally:
        await close_fixture(client, upstream)


@pytest.mark.anyio
async def test_dual_stack_dns_selects_validated_ipv4_for_sdk_protocol_compatibility(
    sdk_without_network, monkeypatch
):
    monkeypatch.setattr(
        reolink_client, "validate_local_host", lambda _host: ("fd00::20", "192.168.1.20")
    )
    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    upstream = sdk_without_network[0]
    try:
        assert upstream.host == "192.168.1.20"
    finally:
        await close_fixture(client, upstream)


@pytest.mark.anyio
async def test_ipv6_only_target_fails_before_sdk_creation(sdk_without_network, monkeypatch):
    monkeypatch.setattr(reolink_client, "validate_local_host", lambda _host: ("fd00::20",))
    client = None
    try:
        with pytest.raises(ReolinkSetupError, match="ipv6_transport_unsupported"):
            client = await ReolinkClient.connect(
                host="camera.lan", username="fixture", password="fixture"
            )
        assert sdk_without_network == []
    finally:
        if client is not None:
            await close_fixture(client, sdk_without_network[0])


@pytest.mark.anyio
@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.20/cgi-bin/api.cgi",
        "https://8.8.8.8/cgi-bin/api.cgi",
        "https://camera.lan/cgi-bin/api.cgi",
        "https://192.168.1.20:444/cgi-bin/api.cgi",
        "https://user:password@192.168.1.20/cgi-bin/api.cgi",
    ],
)
async def test_https_session_denies_downgrade_or_destination_escape(sdk_without_network, url):
    client = await ReolinkClient.connect(
        host="camera.lan", username="fixture", password="fixture", use_https=True, port=443
    )
    upstream = sdk_without_network[0]
    try:
        with pytest.raises(SecurityPolicyError):
            request_for(upstream, url)
    finally:
        await close_fixture(client, upstream)


@pytest.mark.anyio
async def test_adapter_closes_callback_owned_session(sdk_without_network):
    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    upstream = sdk_without_network[0]
    session = upstream._aiohttp_session
    try:
        await client.close()
        assert session.closed
    finally:
        await session.close()


@pytest.mark.anyio
async def test_failed_or_cancelled_setup_closes_owned_sessions(sdk_without_network, monkeypatch):
    from reolink_aio.api import Host

    sessions = []

    async def failed(upstream):
        sessions.append(upstream._aiohttp_session)
        raise asyncio.CancelledError

    monkeypatch.setattr(Host, "get_host_data", failed)
    with pytest.raises(asyncio.CancelledError):
        await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    assert sessions and all(session.closed for session in sessions)


@pytest.mark.anyio
async def test_callback_recreates_strict_session_and_close_survives_logout_failure(
    sdk_without_network, monkeypatch
):
    from reolink_aio.api import Host

    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    upstream = sdk_without_network[0]
    original = upstream._aiohttp_session
    await original.close()
    replacement = upstream._get_aiohttp_session()
    assert replacement is not original
    upstream._aiohttp_session = replacement
    request = request_for(upstream)
    assert request.ssl.verify_mode == ssl.CERT_REQUIRED
    assert request.server_hostname == "camera.lan"
    closed = []

    async def close_connection():
        closed.append(True)

    async def send_logout(**_kwargs):
        pass

    upstream.baichuan._logged_in = True
    upstream.baichuan._connection = SimpleNamespace(receive_futures={}, close=close_connection)
    monkeypatch.setattr(upstream.baichuan, "send", send_logout)

    async def failed_logout(_upstream):
        raise RuntimeError("fixture logout failure")

    monkeypatch.setattr(Host, "logout", failed_logout)
    with pytest.raises(RuntimeError):
        await client.close()
    assert replacement.closed
    assert closed == [True]


@pytest.mark.anyio
async def test_tls_request_cannot_override_verification_or_hostname(sdk_without_network):
    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    upstream = sdk_without_network[0]
    try:
        request = request_for(upstream, ssl=False, server_hostname="wrong-camera.lan")
        assert request.ssl.verify_mode == ssl.CERT_REQUIRED
        assert request.ssl.check_hostname
        assert request.server_hostname == "camera.lan"
    finally:
        await close_fixture(client, upstream)


@pytest.mark.anyio
async def test_baichuan_udp_retries_keep_the_validated_literal(sdk_without_network, monkeypatch):
    from reolink_aio.baichuan import udp_protocol

    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    upstream = sdk_without_network[0]
    connection = udp_protocol.BaichuanUdpConnection(upstream.baichuan._host)
    destinations = []
    connection._transport = SimpleNamespace(
        sendto=lambda _data, address: destinations.append(address)
    )
    ticks = 0

    async def tick(_delay):
        nonlocal ticks
        ticks += 1
        if ticks == 3:
            connection._transport = None

    try:
        with monkeypatch.context() as patch:
            patch.setattr(udp_protocol.asyncio, "sleep", tick)
            await connection._resend_udp_con(b"fixture", 1)
        assert destinations == [("192.168.1.20", 2015), ("192.168.1.20", 2015)]
    finally:
        await close_fixture(client, upstream)


def make_tls_contexts(tmp_path, monkeypatch, *, trusted):
    # Public, disposable test identity only; never installed into host trust.
    fixtures = Path(__file__).parent / "fixtures" / "tls"
    cert_path = fixtures / "camera-cert.pem"
    key_path = fixtures / "camera-test-key.pem"
    if trusted:
        # This process/test only. No certificate is installed into host trust.
        monkeypatch.setenv("SSL_CERT_FILE", str(cert_path))
    else:
        monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    return context


@asynccontextmanager
async def tls_server(context, *, redirect=False):
    requests = []
    names = []
    context.set_servername_callback(lambda _socket, name, _context: names.append(name))

    async def handle(reader, writer):
        try:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            if redirect:
                writer.write(
                    b"HTTP/1.1 302 Found\r\nLocation: https://8.8.8.8/\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\n\r\n"
                )
            else:
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    try:
        yield server.sockets[0].getsockname()[1], requests, names
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("trusted", "hostname", "accepted"),
    [(True, "camera.lan", True), (True, "wrong-camera.lan", False), (False, "camera.lan", False)],
)
async def test_actual_tls_requires_trusted_ca_and_original_hostname(
    sdk_without_network, tmp_path, monkeypatch, trusted, hostname, accepted
):
    from reolink_aio.api import Host

    context = make_tls_contexts(tmp_path, monkeypatch, trusted=trusted)
    observed = []
    monkeypatch.setattr(reolink_client, "validate_local_host", lambda _host: ("127.0.0.1",))

    async def host_data(upstream):
        observed.append(upstream)
        async with upstream._aiohttp_session.post(
            upstream._url, json={"fixture": True}
        ) as response:
            assert response.status == 200

    monkeypatch.setattr(Host, "get_host_data", host_data)
    async with tls_server(context) as (port, requests, names):
        if accepted:
            client = await ReolinkClient.connect(
                host=hostname, username="fixture", password="fixture", port=port
            )
            await client.close()
            assert len(requests) == 1
            assert f"Host: camera.lan:{port}\r\n".encode() in requests[0]
        else:
            with pytest.raises(ReolinkSetupError, match="tls_verification_failed"):
                await ReolinkClient.connect(
                    host=hostname, username="fixture", password="fixture", port=port
                )
            assert requests == []  # No HTTP credentials/body before verification.
        assert names == [hostname]
        assert observed and observed[0]._aiohttp_session.closed


@pytest.mark.anyio
async def test_sdk_certificate_error_does_not_invoke_port_opening_fallback(
    sdk_without_network, tmp_path, monkeypatch
):
    from reolink_aio.api import Host
    from reolink_aio.baichuan.baichuan import Baichuan

    context = make_tls_contexts(tmp_path, monkeypatch, trusted=False)
    monkeypatch.setattr(reolink_client, "validate_local_host", lambda _host: ("127.0.0.1",))
    fallbacks = []

    async def host_data(upstream):
        # Exercise real SDK send -> _login_open_port -> login, not a mocked login.
        await upstream.send([{"cmd": "GetDevInfo", "action": 0, "param": {}}])

    async def denied_ports(_baichuan):
        fallbacks.append(True)
        raise AssertionError("TLS errors must not enter SDK port-opening fallback")

    monkeypatch.setattr(Host, "get_host_data", host_data)
    monkeypatch.setattr(Baichuan, "get_ports", denied_ports)
    async with tls_server(context) as (port, requests, _names):
        with pytest.raises(ReolinkSetupError, match="tls_verification_failed"):
            await ReolinkClient.connect(
                host="camera.lan", username="fixture", password="fixture", port=port
            )
        assert requests == []
        assert fallbacks == []


@pytest.mark.anyio
async def test_http_redirect_is_rejected_before_any_second_destination(
    sdk_without_network, tmp_path, monkeypatch
):
    from reolink_aio.api import Host

    context = make_tls_contexts(tmp_path, monkeypatch, trusted=True)
    monkeypatch.setattr(reolink_client, "validate_local_host", lambda _host: ("127.0.0.1",))
    sessions = []

    async def host_data(upstream):
        sessions.append(upstream._aiohttp_session)
        # Even if a future SDK path asks to follow redirects, the app denies it.
        async with upstream._aiohttp_session.get(upstream._url, allow_redirects=True):
            raise AssertionError("redirect response must not be accepted")

    monkeypatch.setattr(Host, "get_host_data", host_data)
    async with tls_server(context, redirect=True) as (port, requests, _names):
        with pytest.raises(ReolinkSetupError, match="transport_redirect_denied"):
            await ReolinkClient.connect(
                host="camera.lan", username="fixture", password="fixture", port=port
            )
        assert len(requests) == 1
        assert sessions and sessions[0].closed
