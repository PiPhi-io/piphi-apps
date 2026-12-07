from __future__ import annotations

import asyncio
import socket

import httpx
import pytest

from piphi_network_android_tv.adb_sidecar_client import (
    AdbSidecarClient,
    AdbSidecarConfigurationError,
    AdbSidecarProtocolError,
)
from piphi_network_android_tv.network_policy import require_local_endpoint


@pytest.fixture
def companion_http(monkeypatch):
    """Replace only HTTP transport; retain the production client/policy path."""
    requests: list[httpx.Request] = []
    responses: list[httpx.Response] = []
    async_client = httpx.AsyncClient

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return (
            responses.pop(0)
            if responses
            else httpx.Response(200, json={"candidates": []})
        )

    def factory(**kwargs):
        # Even a redirect-enabled client must not redirect companion requests.
        return async_client(
            **kwargs, transport=httpx.MockTransport(handle), follow_redirects=True
        )

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    monkeypatch.delenv("PIPHI_ANDROID_ADB_SIDECAR_URL", raising=False)
    return requests, responses


@pytest.mark.anyio
@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:4213", "http://[::1]:4213", "http://[::ffff:127.0.0.1]:4213"],
)
async def test_sidecar_loopback_endpoint_allowed_with_auth(companion_http, url) -> None:
    requests, _ = companion_http
    client = AdbSidecarClient(base_url=url, token="fixture-token")
    try:
        assert await client.discover_pairing_candidates() == []
        assert len(requests) == 1
        assert requests[0].headers["authorization"] == "Bearer fixture-token"
        assert requests[0].url.path == "/v1/adb/mdns"
    finally:
        await client.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "host", ["8.8.8.8", "[2606:4700:4700::1111]", "0.0.0.0", "[ff02::1]"]
)
async def test_sidecar_public_endpoint_rejected(companion_http, host) -> None:
    requests, _ = companion_http
    client = AdbSidecarClient(base_url=f"http://{host}:4213", token="fixture-token")
    try:
        with pytest.raises(ValueError, match="endpoint"):
            await client.discover_pairing_candidates()
        assert requests == []
    finally:
        await client.close()


@pytest.mark.anyio
@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "::ffff:127.0.0.1"])
async def test_tv_loopback_endpoint_remains_rejected(host) -> None:
    with pytest.raises(ValueError, match="endpoint"):
        await require_local_endpoint(host, 6466)


@pytest.mark.anyio
async def test_sidecar_loopback_still_requires_authentication(
    companion_http, monkeypatch
) -> None:
    requests, _ = companion_http
    monkeypatch.delenv("PIPHI_ANDROID_ADB_SIDECAR_TOKEN", raising=False)
    monkeypatch.delenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", raising=False)
    client = AdbSidecarClient(base_url="http://127.0.0.1:4213", token="")
    try:
        with pytest.raises(AdbSidecarConfigurationError, match="authentication"):
            await client.discover_pairing_candidates()
        assert requests == []
    finally:
        await client.close()


def resolve_to(monkeypatch, addresses):
    async def getaddrinfo(host, port, **kwargs):
        return [
            (
                socket.AF_INET,
                socket.SOCK_STREAM,
                socket.IPPROTO_TCP,
                "",
                (address, port),
            )
            for address in addresses
        ]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", getaddrinfo)


@pytest.mark.anyio
async def test_explicit_environment_sidecar_allows_loopback_dns(
    companion_http, monkeypatch
) -> None:
    requests, _ = companion_http
    resolve_to(monkeypatch, ["127.0.0.1"])
    monkeypatch.setenv("PIPHI_ANDROID_ADB_SIDECAR_URL", "http://localhost:4213")
    client = AdbSidecarClient(token="fixture-token")
    try:
        assert await client.discover_pairing_candidates() == []
        assert len(requests) == 1
    finally:
        await client.close()


@pytest.mark.anyio
async def test_default_sidecar_hostname_cannot_opt_itself_into_loopback(
    companion_http, monkeypatch
) -> None:
    requests, _ = companion_http
    resolve_to(monkeypatch, ["127.0.0.1"])
    client = AdbSidecarClient(token="fixture-token")
    try:
        with pytest.raises(ValueError, match="endpoint"):
            await client.discover_pairing_candidates()
        assert requests == []
    finally:
        await client.close()


@pytest.mark.anyio
async def test_sidecar_dns_checks_all_answers_and_revalidates_each_request(
    companion_http, monkeypatch
) -> None:
    requests, _ = companion_http
    addresses = ["192.168.1.10"]
    resolve_to(monkeypatch, addresses)
    client = AdbSidecarClient(base_url="http://companion:4213", token="fixture-token")
    try:
        assert await client.discover_pairing_candidates() == []
        addresses.append("8.8.8.8")
        with pytest.raises(ValueError, match="endpoint"):
            await client.discover_pairing_candidates()
        assert len(requests) == 1
    finally:
        await client.close()


@pytest.mark.anyio
async def test_sidecar_request_uses_validated_dns_address(
    companion_http, monkeypatch
) -> None:
    requests, _ = companion_http
    resolve_to(monkeypatch, ["192.168.1.10"])
    client = AdbSidecarClient(base_url="http://companion:4213", token="fixture-token")
    try:
        assert await client.discover_pairing_candidates() == []
        assert requests[0].url.host == "192.168.1.10"
        assert requests[0].headers["host"] == "companion:4213"
    finally:
        await client.close()


@pytest.mark.anyio
async def test_sidecar_dns_failure_does_not_send_credentials(
    companion_http, monkeypatch
) -> None:
    requests, _ = companion_http

    async def fail_dns(*args, **kwargs):
        raise socket.gaierror("fixture DNS failure")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", fail_dns)
    client = AdbSidecarClient(base_url="http://companion:4213", token="fixture-token")
    try:
        with pytest.raises(ValueError, match="resolved"):
            await client.discover_pairing_candidates()
        assert requests == []
    finally:
        await client.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "location", ["http://8.8.8.8/steal", "http://192.168.1.20/steal", "/other"]
)
async def test_sidecar_redirect_is_rejected_without_forwarding_credentials(
    companion_http, location
) -> None:
    requests, responses = companion_http
    responses.append(httpx.Response(307, headers={"location": location}))
    client = AdbSidecarClient(
        base_url="http://192.168.1.10:4213", token="fixture-token"
    )
    try:
        with pytest.raises(AdbSidecarProtocolError):
            await client.discover_pairing_candidates()
        assert len(requests) == 1
    finally:
        await client.close()


@pytest.mark.parametrize(
    "url",
    [
        "http://user:password@127.0.0.1:4213",
        "http://@127.0.0.1:4213",
        "http://127.0.0.1:4213/path",
        "http://127.0.0.1:4213?next=//8.8.8.8",
        "http://127.0.0.1:4213#fragment",
        "http://127.0.0.1\\@8.8.8.8:4213",
        "http://%31%32%37.0.0.1:4213",
        "http://127.0.0.1:0",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:\n4213",
        "file:///companion",
    ],
)
def test_sidecar_rejects_ambiguous_or_non_root_authority(companion_http, url) -> None:
    requests, _ = companion_http
    with pytest.raises(ValueError):
        AdbSidecarClient(base_url=url, token="fixture-token")
    assert requests == []
