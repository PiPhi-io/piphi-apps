import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
import pytest_asyncio

from piphi_network_aqara.cloud.client import (
    AqaraCloudAuthError,
    AqaraCloudClient,
    AqaraCloudRateLimitError,
    AqaraCloudRequestError,
    AqaraWriteUncertain,
)
from piphi_network_aqara.cloud.models import AqaraCloudCredentials

pytestmark = pytest.mark.asyncio
CREDS = AqaraCloudCredentials(
    region="us", app_id="test", key_id="test", app_key="test", access_token="synthetic", open_id="test",
)


@pytest.fixture
def peer():
    return Mock()


@pytest.fixture
def sleep():
    return AsyncMock()


@pytest_asyncio.fixture
async def client(peer, sleep):
    async with httpx.AsyncClient(transport=httpx.MockTransport(peer)) as http:
        yield AqaraCloudClient(
            http_client=http, test_api_base_url="https://test.invalid",
            wall_clock=lambda: 0.25, sleeper=sleep,
        )


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("header", ["120", "Thu, 01 Jan 1970 00:00:31 GMT"])
async def test_query_fails_without_shortening_server_wait(client, peer, sleep, status, header):
    peer.return_value = httpx.Response(status, headers={"Retry-After": header}, text="synthetic")
    error = AqaraCloudRateLimitError if status == 429 else AqaraCloudRequestError
    with pytest.raises(error) as caught:
        await client.list_devices(CREDS, position_id="synthetic")
    assert "synthetic" not in str(caught.value)
    assert sleep.await_args_list == []
    peer.assert_called_once()


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize(("header", "delay"), [
    ("30", 30), ("Thu, 01 Jan 1970 00:00:12 GMT", 11.75), ("NaN", 1), ("-5", 1),
])
async def test_query_waits_before_retry(client, peer, sleep, status, header, delay):
    peer.side_effect = [
        httpx.Response(status, headers={"Retry-After": header}),
        httpx.Response(200, json={"code": 0, "result": {}}),
    ]
    assert await client.list_devices(CREDS) == []
    sleep.assert_awaited_once_with(delay)
    assert peer.call_count == 2


async def test_transport_fallback_is_bounded_and_redacted(client, peer, sleep):
    client.retry_delay_seconds = 20
    peer.side_effect = httpx.ConnectError("synthetic")
    with pytest.raises(AqaraCloudRequestError) as caught:
        await client.list_devices(CREDS)
    assert "synthetic" not in str(caught.value)
    assert caught.value.__cause__ is None
    assert [call.args for call in sleep.await_args_list] == [(20,), (30,)]
    assert peer.call_count == 3


async def test_cancelled_wait_stops_query(client, peer, sleep):
    peer.return_value = httpx.Response(503, headers={"Retry-After": "5"})
    sleep.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        await client.list_devices(CREDS)
    peer.assert_called_once()


async def test_transport_wait_cancellation_has_no_raw_exception_context(client, peer, sleep):
    peer.side_effect = httpx.ReadTimeout("synthetic")
    sleep.side_effect = asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError) as caught:
        await client.list_devices(CREDS)
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None
    peer.assert_called_once()


@pytest.mark.parametrize("status", [429, 503])
async def test_mixed_failures_share_attempt_budget_and_use_current_delay(client, peer, sleep, status):
    peer.side_effect = [
        httpx.ConnectError("synthetic"),
        httpx.Response(status, headers={"Retry-After": "9"}),
        httpx.Response(503, headers={"Retry-After": "15"}),
    ]
    with pytest.raises(AqaraCloudRequestError) as caught:
        await client.list_devices(CREDS)
    assert "ConnectError" not in str(caught.value)
    assert caught.value.__context__ is None
    assert [call.args for call in sleep.await_args_list] == [(1,), (9,)]
    assert peer.call_count == 3


@pytest.mark.parametrize(("code", "field", "detail", "error", "label"), [
    ("401", "message", "synthetic", AqaraCloudAuthError, "accessToken invalid"),
    (4001, "message", "invalid_grant synthetic", AqaraCloudAuthError, "invalid_grant"),
    (5001, "msgDetails", "resource missing synthetic", AqaraCloudRequestError, "resource missing"),
    ("synthetic-code", "message", "synthetic", AqaraCloudRequestError, "Aqara"),
    (9999, "msgDetails", "token expired synthetic", AqaraCloudAuthError, "Aqara"),
])
async def test_provider_errors_use_safe_labels(client, peer, sleep, code, field, detail, error, label):
    peer.return_value = httpx.Response(200, json={"code": code, field: detail})
    with pytest.raises(error) as caught:
        await client.list_devices(CREDS)
    assert label in str(caught.value)
    assert "synthetic" not in repr(caught.value)
    assert caught.value.__context__ is None
    peer.assert_called_once()
    sleep.assert_not_awaited()


@pytest.mark.parametrize("status", [429, 503])
async def test_retry_after_never_replays_mutation(client, peer, sleep, status):
    peer.return_value = httpx.Response(status, headers={"Retry-After": "5"})
    with pytest.raises(AqaraWriteUncertain):
        await client.run_scene(CREDS, scene_id="synthetic")
    peer.assert_called_once()
    sleep.assert_not_awaited()
