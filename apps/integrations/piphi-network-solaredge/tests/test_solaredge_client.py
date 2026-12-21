from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from solar_edge.clock import FrozenClock
from solar_edge.oauth import SolarEdgeOAuthClient
from solar_edge.schemas import DeviceConfig
from solar_edge.solaredge_client import (
    SolarEdgeAuthenticationError,
    SolarEdgeContractError,
    SolarEdgePermissionError,
    SolarEdgeRateLimitError,
    SolarEdgeV2Client,
)

NOW = dt.datetime(2026, 11, 28, 20, tzinfo=dt.timezone.utc)
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "solaredge-v2-contract.json").read_text())


def config(**updates):
    values = {
        "id": "site-one", "site_id": 1234567, "access_token": "access-one",
        "refresh_token": "refresh-one", "token_expires_at": NOW + dt.timedelta(hours=1),
    }
    values.update(updates)
    return DeviceConfig(**values)


@pytest.mark.anyio
@pytest.mark.parametrize("power", [
    {}, {"lastUpdateTime": NOW.isoformat(), "measurements": []},
    {"measurements": [{"type": "production", "value": 42}]},
    {"to": NOW.isoformat(), "measurements": [{"type": "production", "value": 42}]},
    {"timestamp": NOW.isoformat(), "measurements": [{"type": "production", "value": None}]},
    {"timestamp": NOW.isoformat(), "measurements": [{"type": "production", "value": True}]},
    {"timestamp": NOW.isoformat(), "measurements": [{"type": "soc", "value": 70}]},
    {"timestamp": "2026-11-28T19:39:59Z", "values": {"pv": 42}},
    {"timestamp": "2026-11-28T20:01:00Z", "values": {"pv": 42}},
    {"timestamp": "2026-11-28T20:00:00", "values": {"pv": 42}},
    {"timestamp": NOW.isoformat(), "values": {"pv": [{"date": "2026-11-26T00:00:00Z", "value": 1}]}},
    {"timestamp": NOW.isoformat(), "values": {"pv": [{"timestamp": "invalid", "value": 1}]}},
])
async def test_unusable_power_cannot_borrow_overview_or_window_time(power):
    def handler(request):
        if request.url.path.endswith("/power"):
            return httpx.Response(200, json={"power": power})
        return httpx.Response(200, json={"lastUpdateTime": NOW.isoformat(), "production": {"total": 1}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = SolarEdgeV2Client(http_client=http, clock=FrozenClock(NOW))
        await client.authenticate(config())
        with pytest.raises(SolarEdgeContractError):
            await client.read(include_summary=True)


@pytest.mark.anyio
async def test_newest_measured_zero_is_valid_even_out_of_order():
    payload = {"power": {"values": {"pv": [
        {"timestamp": "2026-11-28T11:40:00-08:00", "value": 0},
        {"timestamp": "2026-11-26T19:59:00Z", "value": 10},
    ]}}}
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as http:
        client = SolarEdgeV2Client(http_client=http, clock=FrozenClock(NOW))
        await client.authenticate(config())
        reading = await client.read(include_summary=False)
    assert reading.production_power_w == 0
    assert reading.last_update == "2026-11-28T19:40:00+00:00"


@pytest.mark.anyio
@pytest.mark.parametrize("override", ["environment", "api", "token", "authorize"])
async def test_fixture_switch_cannot_redirect_production_endpoints(monkeypatch, override):
    endpoint = "http://127.0.0.1:1234/v2"
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: pytest.fail("unexpected request"))) as http:
        if override == "environment":
            monkeypatch.setenv("PIPHI_SOLAREDGE_V2_BASE_URL", endpoint)
            monkeypatch.setenv("PIPHI_SOLAREDGE_ALLOW_INSECURE_TEST_ENDPOINTS", "true")
        with pytest.raises(ValueError):
            if override in {"environment", "api"}:
                SolarEdgeV2Client(http_client=http, base_url=endpoint if override == "api" else None)
            else:
                key = "base_url" if override == "token" else "authorize_url"
                SolarEdgeOAuthClient(http_client=http, **{key: endpoint})


@pytest.mark.anyio
async def test_v2_contract_normalizes_frozen_site_power_overview_and_inventory() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers["Authorization"] == "Bearer access-one"
        payloads = {
            "/v2/sites/1234567": FIXTURE["site"],
            "/v2/sites/1234567/devices": FIXTURE["devices"],
            "/v2/sites/1234567/power": FIXTURE["power"],
            "/v2/sites/1234567/overview": FIXTURE["overview"],
        }
        return httpx.Response(200, json=payloads[request.url.path])

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = SolarEdgeV2Client(http_client=http, clock=FrozenClock(NOW))
    await client.authenticate(config())
    reading = await client.read(include_summary=True)

    assert reading.production_power_w == 5200
    assert reading.consumption_power_w == 2100
    assert reading.grid_power_w == -3100
    assert reading.battery_power_w is None
    assert reading.today_energy_kwh == 18.5
    assert reading.timezone == "America/Los_Angeles"
    assert reading.devices[0].serial_number == "SYNTHETIC-INVERTER-1"
    power_request = next(item for item in requests if item.url.path.endswith("/power"))
    query = parse_qs(power_request.url.query.decode())
    assert set(query) == {"from", "to"}
    assert all(item.url.path.startswith("/v2/") for item in requests)
    assert all("api_key" not in str(item.url) for item in requests)
    await http.aclose()


@pytest.mark.anyio
async def test_inventory_pagination_rejects_repeated_tokens() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/devices"):
            return httpx.Response(200, json={"devices": {"items": [], "nextPageToken": "repeat"}})
        return httpx.Response(200, json={"site": {"id": 1234567}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = SolarEdgeV2Client(http_client=http, clock=FrozenClock(NOW))
    with pytest.raises(SolarEdgeContractError, match="repeated"):
        await client.authenticate(config())
    await http.aclose()


@pytest.mark.anyio
async def test_expired_token_refreshes_once_rotates_both_tokens_and_retries_401() -> None:
    calls: list[tuple[str, str, dict | None]] = []
    token_number = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_number
        body = __import__("json").loads(request.content or b"{}")
        calls.append((request.method, request.url.path, body))
        if request.url.path == "/v2/oauth2/token":
            token_number += 1
            expected = "refresh-one" if token_number == 1 else "refresh-2"
            assert body["refresh_token"] == expected
            return httpx.Response(200, json={"access_token": f"access-{token_number + 1}", "refresh_token": f"refresh-{token_number + 1}", "expires_in": 7200})
        if request.url.path.endswith("/devices"):
            return httpx.Response(403, json={"detail": "DEVICE_DATA scope not granted"})
        if request.url.path == "/v2/sites/1234567" and request.headers["Authorization"] == "Bearer access-2":
            return httpx.Response(401, json={"detail": "expired"})
        return httpx.Response(200, json={"site": {"id": 1234567}})

    updates = []
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = SolarEdgeV2Client(
        http_client=http, clock=FrozenClock(NOW), client_id="client", client_secret="secret",
        token_update=lambda *args: updates.append(args),
    )
    await client.authenticate(config(token_expires_at=NOW - dt.timedelta(seconds=1)))
    assert [item[2]["grant_type"] for item in calls if item[1].endswith("/token")] == ["refresh_token", "refresh_token"]
    assert updates[-1][2] == "refresh-3"
    await http.aclose()


@pytest.mark.anyio
async def test_403_and_429_are_typed_redacted_and_retry_after_is_preserved() -> None:
    responses = iter([
        httpx.Response(403, json={"detail": "secret-canary"}),
        httpx.Response(429, headers={"Retry-After": "120"}, json={"detail": "secret-canary"}),
    ])
    http = httpx.AsyncClient(transport=httpx.MockTransport(lambda _request: next(responses)))
    client = SolarEdgeV2Client(http_client=http, clock=FrozenClock(NOW))
    with pytest.raises(SolarEdgePermissionError, match="authorization") as denied:
        await client.authenticate(config())
    assert "canary" not in str(denied.value)
    with pytest.raises(SolarEdgeRateLimitError) as limited:
        await client.authenticate(config())
    assert limited.value.retry_after_seconds == 120
    await http.aclose()
