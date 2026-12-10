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
@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("protocol", ["tcp", "udp"])
async def test_failed_prelogin_setup_closes_sdk_connection_without_login_commands(
    monkeypatch, cancelled, protocol
):
    from reolink_aio.api import Host
    from reolink_aio.baichuan.tcp_protocol import BaichuanTcpConnection
    from reolink_aio.baichuan.udp_protocol import BaichuanUdpConnection

    observed = []
    closed = []
    sent = []
    connection = (
        BaichuanTcpConnection("192.168.1.20", 9000)
        if protocol == "tcp" else BaichuanUdpConnection("192.168.1.20")
    )
    close_future = asyncio.get_running_loop().create_future()
    close_future.set_result(None)
    connection._transport = SimpleNamespace(close=lambda: closed.append(True))
    connection._protocol = SimpleNamespace(
        close_future=close_future, client_id=None, host_id=None, drop_coroutine=None
    )

    async def no_send(*_args, **_kwargs):
        sent.append(True)
        raise AssertionError("Pre-login teardown must not send a device command")

    async def failed_setup(upstream):
        observed.append(upstream)
        assert not upstream.baichuan.login_sucess
        upstream.baichuan._connection = connection
        monkeypatch.setattr(upstream.baichuan, "send", no_send)
        if cancelled:
            raise asyncio.CancelledError
        raise RuntimeError("fixture login failure")

    monkeypatch.setattr(reolink_client, "validate_local_host", lambda _host: ("192.168.1.20",))
    monkeypatch.setattr(Host, "get_host_data", failed_setup)
    monkeypatch.setattr(Host, "send", no_send)
    try:
        with pytest.raises(asyncio.CancelledError if cancelled else ReolinkSetupError):
            await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
        assert closed == [True]
        assert connection._transport is None
        assert connection._protocol is None
        assert sent == []
        assert observed[0]._aiohttp_session.closed
    finally:
        for upstream in observed:
            await upstream._aiohttp_session.close()


@pytest.mark.anyio
async def test_unsupported_sdk_is_rejected_before_dns_or_private_teardown(monkeypatch):
    resolved = []
    monkeypatch.setattr(reolink_client, "distribution_version", lambda _name: "0.23.2")
    monkeypatch.setattr(reolink_client, "validate_local_host", lambda _host: resolved.append(True))
    with pytest.raises(ReolinkSetupError, match="sdk_version_unsupported"):
        await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    assert resolved == []

    class UnsupportedBaichuan:
        login_sucess = False

        @property
        def _connection(self):
            raise AssertionError("Unsupported SDK internals must not be accessed")

    with pytest.raises(ReolinkSetupError, match="sdk_version_unsupported"):
        await reolink_client._close_baichuan_connection(UnsupportedBaichuan())


@pytest.mark.anyio
async def test_cancelled_prelogin_cleanup_failure_preserves_cancellation(
    sdk_without_network, monkeypatch, caplog
):
    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    upstream = sdk_without_network[0]

    async def failed_close():
        raise RuntimeError("fixture-sensitive-connection-detail")

    async def cancelled_send(**_kwargs):
        raise asyncio.CancelledError

    async def callback():
        pass

    upstream.baichuan._connection = SimpleNamespace(close=failed_close)
    monkeypatch.setattr(upstream.baichuan, "send", cancelled_send)
    try:
        with (
            caplog.at_level("DEBUG", logger=reolink_client.__name__),
            pytest.raises(asyncio.CancelledError),
        ):
            await client.subscribe(callback, "cancelled-cleanup-fixture")
        assert "fixture-sensitive-connection-detail" not in caplog.text
        assert not upstream.baichuan._ext_callback
        assert not upstream.baichuan._subscribed
    finally:
        upstream.baichuan._connection = None
        await client.close()


@pytest.mark.anyio
async def test_logout_then_cancelled_relogin_closes_replacement_connection(monkeypatch):
    from reolink_aio.api import Host
    from reolink_aio.baichuan.tcp_protocol import BaichuanTcpConnection

    from piphi_network_reolink.transport import PinnedHttpSessions

    closed = []
    commands = []

    def wire(identity):
        connection = BaichuanTcpConnection("192.168.1.20", 9000)
        close_future = asyncio.get_running_loop().create_future()
        close_future.set_result(None)
        connection._transport = SimpleNamespace(close=lambda: closed.append(identity))
        connection._protocol = SimpleNamespace(receive_futures={}, close_future=close_future)
        return connection

    transport = PinnedHttpSessions(
        hostname="camera.lan", address="192.168.1.20", use_https=True, port=443, timeout=1
    )
    upstream = Host(
        "192.168.1.20", "fixture", "fixture", port=443, use_https=True,
        aiohttp_get_session_callback=transport.session,
    )
    client = ReolinkClient(upstream, transport)
    baichuan = upstream.baichuan
    previous = wire("previous")
    replacement = wire("replacement")

    async def first_nonce():
        baichuan._connection = previous
        return "fixture-nonce"

    async def no_network_send(*_args, **kwargs):
        commands.append(kwargs.get("cmd_id"))
        return "<body/>"

    async def cancelled_nonce():
        baichuan._connection = replacement
        raise asyncio.CancelledError

    monkeypatch.setattr(baichuan, "_get_nonce", first_nonce)
    monkeypatch.setattr(baichuan, "send", no_network_send)
    try:
        await baichuan.login()
        assert baichuan.login_sucess and baichuan._logged_in
        await baichuan.logout()
        assert not baichuan._logged_in and baichuan.login_sucess
        assert closed == ["previous"]
        commands_before_relogin = list(commands)
        monkeypatch.setattr(baichuan, "_get_nonce", cancelled_nonce)
        with pytest.raises(asyncio.CancelledError):
            await baichuan.login()
        assert not baichuan._logged_in and baichuan.login_sucess

        await client.close()
        await client.close()
        assert closed == ["previous", "replacement"]
        assert replacement._transport is None and replacement._protocol is None
        assert commands == commands_before_relogin
        assert not baichuan._ext_callback
        assert not baichuan._subscribed
        assert baichuan._keepalive_task is None
        assert transport._sessions and all(session.closed for session in transport._sessions)
    finally:
        await previous.close()
        await replacement.close()
        await transport.close()


@pytest.mark.anyio
async def test_callback_recreates_strict_session_and_close_survives_logout_failure(
    sdk_without_network, monkeypatch
):
    from reolink_aio.api import Host
    from reolink_aio.baichuan.tcp_protocol import BaichuanTcpConnection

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

    async def send_logout(**_kwargs):
        pass

    upstream.baichuan._logged_in = True
    upstream.baichuan._login_sucess = True
    connection = BaichuanTcpConnection("192.168.1.20", 9000)
    close_future = asyncio.get_running_loop().create_future()
    close_future.set_result(None)
    connection._transport = SimpleNamespace(close=lambda: closed.append(True))
    connection._protocol = SimpleNamespace(receive_futures={}, close_future=close_future)
    upstream.baichuan._connection = connection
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
async def test_explicit_proxy_is_denied(sdk_without_network):
    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    upstream = sdk_without_network[0]
    try:
        with pytest.raises(SecurityPolicyError, match="transport_target_denied"):
            request_for(upstream, proxy=URL("http://192.168.1.30:8080"))
        assert upstream._aiohttp_session.trust_env is False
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


@pytest.mark.anyio
async def test_sdk_redirect_cannot_invoke_port_opening_fallback(
    sdk_without_network, tmp_path, monkeypatch
):
    from reolink_aio.api import Host
    from reolink_aio.baichuan.baichuan import Baichuan

    context = make_tls_contexts(tmp_path, monkeypatch, trusted=True)
    monkeypatch.setattr(reolink_client, "validate_local_host", lambda _host: ("127.0.0.1",))
    fallbacks = []
    sessions = []

    async def host_data(upstream):
        sessions.append(upstream._aiohttp_session)
        # Real SDK send/login passes allow_redirects=False.
        await upstream.send([{"cmd": "GetDevInfo", "action": 0, "param": {}}])

    async def denied_ports(_baichuan):
        fallbacks.append(True)
        raise AssertionError("redirects must not enter SDK port-opening fallback")

    monkeypatch.setattr(Host, "get_host_data", host_data)
    monkeypatch.setattr(Baichuan, "get_ports", denied_ports)
    async with tls_server(context, redirect=True) as (port, requests, _names):
        with pytest.raises(ReolinkSetupError, match="transport_redirect_denied"):
            await ReolinkClient.connect(
                host="camera.lan", username="fixture", password="fixture", port=port
            )
        assert len(requests) == 1
        assert fallbacks == []
        assert sessions and sessions[0].closed


@pytest.mark.anyio
@pytest.mark.parametrize("logged_in", [False, True])
async def test_cancelled_sdk_subscription_unregisters_and_closes_connection(
    sdk_without_network, monkeypatch, logged_in
):
    from reolink_aio.baichuan.tcp_protocol import BaichuanTcpConnection

    client = await ReolinkClient.connect(host="camera.lan", username="fixture", password="fixture")
    upstream = sdk_without_network[0]
    baichuan = upstream.baichuan
    closed = []

    async def send(*, cmd_id, **_kwargs):
        if cmd_id == 31:
            raise asyncio.CancelledError

    async def callback():
        pass

    baichuan._logged_in = logged_in
    baichuan._login_sucess = logged_in
    connection = BaichuanTcpConnection("192.168.1.20", 9000)
    close_future = asyncio.get_running_loop().create_future()
    close_future.set_result(None)
    connection._transport = SimpleNamespace(close=lambda: closed.append(True))
    connection._protocol = SimpleNamespace(receive_futures={}, close_future=close_future)
    baichuan._connection = connection
    monkeypatch.setattr(baichuan, "send", send)
    try:
        with pytest.raises(asyncio.CancelledError):
            await client.subscribe(callback, "cancelled-fixture")
        assert closed == [True]
        await client.close()
        assert not baichuan._ext_callback
        assert not baichuan._subscribed
        assert not baichuan._logged_in
        assert closed == [True]
        assert upstream._aiohttp_session.closed
    finally:
        # Make a failing regression leave no SDK subscription behind.
        baichuan.unregister_callback("cancelled-fixture")
        await baichuan.unsubscribe_events()
        await upstream._aiohttp_session.close()
