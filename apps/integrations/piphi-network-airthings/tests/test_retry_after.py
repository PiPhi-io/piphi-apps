from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

import piphi_network_airthings.runtime as runtime
from piphi_network_airthings.cloud.client import (
    AirthingsCloudClient,
    AirthingsCloudRateLimitError,
    AirthingsCredentials,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("header", "value", "expected_delay", "expected_sleeps"),
    [
        ("Retry-After", None, None, [1.0, 2.0]),
        ("Retry-After", "NaN", None, [1.0, 2.0]),
        ("X-RateLimit-Retry-After", "Infinity", None, [1.0, 2.0]),
        ("Retry-After", "-Infinity", None, [1.0, 2.0]),
        ("Retry-After", "1e999", None, [1.0, 2.0]),
        ("Retry-After", "2.5", 2.5, [2.5, 2.5]),
        ("Retry-After", "Wed, 01 Jan 2020 00:00:00 GMT", 0.0, [0.0, 0.0]),
        ("Retry-After", "Thu, 01 Jan 2099 00:00:00 GMT", 3600.0, []),
        ("Retry-After", "1e100", 3600.0, []),
    ],
)
async def test_provider_rate_limit_uses_only_finite_bounded_delays(
    monkeypatch, header, value, expected_delay, expected_sleeps,
) -> None:
    requests = []
    sleeps = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        assert request.url.path == "/v1/token"
        headers = {"X-RateLimit-Remaining": "0"}
        if value is not None:
            headers[header] = value
        return httpx.Response(429, headers=headers)

    async def capture_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("piphi_network_airthings.cloud.client.random.uniform", lambda *_: 1.0)
    monkeypatch.setattr("piphi_network_airthings.cloud.client.asyncio.sleep", capture_sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        cloud = AirthingsCloudClient(http_client=http_client)
        with pytest.raises(AirthingsCloudRateLimitError) as error:
            await cloud.list_account_ids(AirthingsCredentials("fixture-client", "fixture-placeholder"))

    assert sleeps == expected_sleeps
    assert len(requests) == len(expected_sleeps) + 1
    assert error.value.retry_after_seconds == expected_delay
    assert error.value.quota_remaining == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_delay", ["NaN", "Infinity"])
async def test_command_rate_limit_with_invalid_delay_reports_429_and_keeps_state(
    async_client, monkeypatch, caplog, invalid_delay,
) -> None:
    config_id = "cfg-retry-after"
    config = {
        "id": config_id,
        "container_id": "container-1",
        "client_id": "fixture-client",
        "client_secret": "fixture-placeholder",
        "account_id": "fixture-account",
        "serial_number": "fixture-serial",
    }
    now = datetime.now(UTC).isoformat()
    sensor_reads = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal sensor_reads
        match request.url.path:
            case "/v1/token":
                return httpx.Response(200, json={"access_token": "fixture-token", "expires_in": 3600})
            case "/v1/accounts":
                return httpx.Response(200, json={"accounts": [{"id": config["account_id"]}]})
            case "/v1/accounts/fixture-account/devices":
                return httpx.Response(200, json={"devices": [{
                    "serialNumber": config["serial_number"], "name": "Fixture",
                    "type": "WAVE_MINI", "sensors": ["temp"],
                }]})
            case "/v1/accounts/fixture-account/sensors":
                sensor_reads += 1
                if sensor_reads == 1:
                    return httpx.Response(200, json={"results": [{
                        "serialNumber": config["serial_number"],
                        "data": {"recorded": now, "temp": 22.0},
                    }]})
                return httpx.Response(429, headers={"Retry-After": invalid_delay})
            case _:
                pytest.fail("Unexpected provider path")

    async def discard_delivery(**_kwargs) -> bool:
        return True

    async def reject_network_request(*_args, **_kwargs):
        pytest.fail("Unexpected outbound HTTP request")

    caplog.set_level(logging.INFO, logger="piphi_network_airthings")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", reject_network_request)
    monkeypatch.setattr(runtime, "_utc_now_iso", lambda: now)
    monkeypatch.setattr(runtime, "telemetry_client", SimpleNamespace(send_metrics=discard_delivery))
    monkeypatch.setattr(runtime, "event_client", SimpleNamespace(send_event=discard_delivery))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        runtime.set_cloud_client(AirthingsCloudClient(http_client=http_client, retry_attempts=1))
        assert (await async_client.post("/config", json=config)).status_code == 200
        response = await async_client.post(
            "/command", json={"command": "refresh", "entity_id": f"device:{config_id}"},
        )

    assert response.status_code == 429
    assert response.json() == {"detail": "Airthings consumer cloud rate limit exceeded."}
    assert sensor_reads == 2
    assert runtime.poll_status[config_id]["retry_after_seconds"] is None
    assert runtime.registry.state_snapshots[config_id]["state"]["temperature_c"] == 22.0
    for sensitive in ("fixture-placeholder", "fixture-token", "fixture-serial", "fixture-account"):
        assert sensitive not in response.text
        assert sensitive not in caplog.text
