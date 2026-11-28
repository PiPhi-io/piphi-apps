from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from piphi_network_tesla_ev.fake_fleet import ControlledClock, FakeFleetTransport, VIN
from piphi_network_tesla_ev.oauth import OAuthSettings, TeslaOAuthClient
from piphi_network_tesla_ev.tesla import MAX_RETRY_AFTER_SECONDS, TeslaAPIError, TeslaClient


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("status", "payload", "category", "retryable"),
    [
        (401, {"error": "expired"}, "authentication_required", False),
        (403, {"error": "forbidden"}, "scope_or_consent_denied", False),
        (408, {"error": "timeout"}, "request_timeout", True),
        (421, {"error": "wrong region"}, "wrong_region", False),
        (429, {"error": "limited"}, "rate_limited", True),
        (500, {"error": "outage"}, "vendor_unavailable", True),
        (402, {"error": "billing disabled"}, "billing_suspended", False),
    ],
)
async def test_http_failure_matrix_uses_typed_policy(status: int, payload: dict, category: str, retryable: bool) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=payload, request=request)

    client = TeslaClient("token", transport=httpx.MockTransport(handler))
    with pytest.raises(TeslaAPIError) as raised:
        await client.vehicle_summary(VIN)
    assert raised.value.category == category
    assert raised.value.retryable is retryable


@pytest.mark.anyio
async def test_retry_after_seconds_and_http_date_are_capped_with_controlled_clock() -> None:
    clock = ControlledClock(datetime(2026, 11, 28, 12, tzinfo=UTC))
    responses = iter([
        httpx.Response(429, headers={"Retry-After": "999999"}, json={"error": "limited"}),
        httpx.Response(429, headers={"Retry-After": "Sat, 28 Nov 2026 12:02:00 GMT"}, json={"error": "limited"}),
    ])

    def handler(request: httpx.Request) -> httpx.Response:
        response = next(responses)
        response.request = request
        return response

    client = TeslaClient("token", transport=httpx.MockTransport(handler), now=clock.now)
    with pytest.raises(TeslaAPIError) as first:
        await client.list_vehicles()
    assert first.value.retry_after_seconds == MAX_RETRY_AFTER_SECONDS
    with pytest.raises(TeslaAPIError) as second:
        await client.list_vehicles()
    assert second.value.retry_after_seconds == 120


@pytest.mark.anyio
async def test_pagination_consumes_official_envelopes_without_high_level_mocking() -> None:
    pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        pages.append(page)
        item = {"id": f"product-{page}", "vin": f"VIN-{page}", "state": "asleep"}
        return httpx.Response(
            200,
            json={"response": [item], "pagination": {"next": page + 1 if page == 1 else None}},
            request=request,
        )

    client = TeslaClient("token", transport=httpx.MockTransport(handler))
    vehicles = await client.list_vehicles()
    assert pages == [1, 2]
    assert [item["id"] for item in vehicles] == ["product-1", "product-2"]


@pytest.mark.anyio
async def test_location_endpoint_is_omitted_unless_explicitly_enabled() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.get("endpoints", ""))
        return httpx.Response(200, json={"response": {}}, request=request)

    client = TeslaClient("token", transport=httpx.MockTransport(handler))
    await client.vehicle_data(VIN, include_location=False)
    await client.vehicle_data(VIN, include_location=True)
    assert "location_data" not in seen[0] and "drive_state" not in seen[0]
    assert "location_data" in seen[1] and "drive_state" in seen[1]


@pytest.mark.anyio
async def test_refresh_rotation_rejects_reused_token_at_transport_boundary() -> None:
    clock = ControlledClock()
    transport = FakeFleetTransport(clock)
    settings = OAuthSettings("fixture-client", "fixture-secret", "https://example.invalid/callback")
    oauth = TeslaOAuthClient(settings, transport=transport, wall_clock=clock.time)
    from piphi_network_tesla_ev.oauth import OAuthFlow

    flow = OAuthFlow("flow", "state", "verifier", "na", ("openid", "offline_access", "vehicle_device_data"), None, clock.monotonic() + 10)
    tokens = await oauth.exchange_code("fixture-code", flow)
    old_refresh = tokens.refresh_token
    rotated = await oauth.refresh(tokens)
    assert rotated.refresh_token != old_refresh
    with pytest.raises(Exception, match="login_required"):
        await oauth.refresh(tokens)
