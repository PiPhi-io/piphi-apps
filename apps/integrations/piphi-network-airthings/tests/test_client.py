from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from piphi_network_airthings.cloud.client import (
    ACCOUNTS_BASE_URL_ENV,
    ALLOW_INSECURE_TEST_ENDPOINTS_ENV,
    CONSUMER_BASE_URL_ENV,
    AirthingsCloudAuthError,
    AirthingsCloudClient,
    AirthingsCloudContractError,
    AirthingsCloudDeviceRemovedError,
    AirthingsCloudRateLimitError,
    AirthingsCloudRequestError,
    AirthingsCredentials,
    airthings_cloud_client_from_environment,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("expires_in", [1, 30, 60, 120])
async def test_token_cache_never_outlives_provider_expiry(expires_in) -> None:
    def handler(_request):
        return httpx.Response(200, json={"access_token": "fixture", "expires_in": expires_in})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = AirthingsCloudClient(http_client=http_client)
        credentials = AirthingsCredentials("fixture-client", "fixture-secret")
        await client._access_token(credentials)
        remaining = (
            client._token_cache[credentials.cache_key()].expires_at - datetime.now(UTC)
        ).total_seconds()
        assert 0 < remaining < expires_in


@pytest.mark.asyncio
@pytest.mark.parametrize("expires_in", [0, -1])
async def test_token_rejects_nonpositive_provider_expiry(expires_in) -> None:
    def handler(_request):
        return httpx.Response(200, json={"access_token": "fixture", "expires_in": expires_in})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = AirthingsCloudClient(http_client=http_client)
        with pytest.raises(AirthingsCloudContractError, match="expiry"):
            await client._access_token(AirthingsCredentials("client", "secret"))


@pytest.mark.asyncio
async def test_token_renewal_revalidates_selected_account_access() -> None:
    account_calls = 0
    device_calls = 0

    def handler(request):
        nonlocal account_calls, device_calls
        if request.url.path == "/v1/token":
            return httpx.Response(200, json={"access_token": "fixture", "expires_in": 3600})
        if request.url.path == "/v1/accounts":
            account_calls += 1
            selected = "selected" if account_calls == 1 else "other"
            return httpx.Response(200, json={"accounts": [{"id": selected}]})
        device_calls += 1
        return httpx.Response(200, json={"devices": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = AirthingsCloudClient(http_client=http_client)
        credentials = AirthingsCredentials("client", "secret")
        await client.list_devices(credentials, account_id="selected")
        client._token_cache[credentials.cache_key()].expires_at = datetime.now(UTC) - timedelta(seconds=1)
        with pytest.raises(AirthingsCloudAuthError, match="not accessible"):
            await client.list_devices(credentials, account_id="selected")
    assert account_calls == 2
    assert device_calls == 1


@pytest.mark.asyncio
async def test_close_forgets_auth_without_closing_borrowed_transport() -> None:
    def handler(_request):
        return httpx.Response(200, json={"access_token": "fixture", "expires_in": 3600})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = AirthingsCloudClient(http_client=http_client)
        credentials = AirthingsCredentials("client", "secret")
        await client._access_token(credentials)
        client._validated_accounts.add((credentials.cache_key(), "selected"))
        await client.aclose()
        assert not client._token_cache
        assert not client._validated_accounts
        assert not http_client.is_closed


def test_runtime_client_rejects_non_official_https_overrides(monkeypatch) -> None:
    monkeypatch.setenv(ACCOUNTS_BASE_URL_ENV, "https://accounts.example.test/")
    monkeypatch.setenv(CONSUMER_BASE_URL_ENV, "https://consumer.example.test/")

    with pytest.raises(ValueError, match="official Airthings endpoint"):
        airthings_cloud_client_from_environment()


def test_runtime_client_rejects_insecure_override_without_test_opt_in(monkeypatch) -> None:
    monkeypatch.setenv(ACCOUNTS_BASE_URL_ENV, "http://127.0.0.1:38001")

    with pytest.raises(ValueError, match=ALLOW_INSECURE_TEST_ENDPOINTS_ENV):
        airthings_cloud_client_from_environment()


def test_runtime_client_allows_insecure_fixture_with_explicit_test_opt_in(monkeypatch) -> None:
    monkeypatch.setenv(ACCOUNTS_BASE_URL_ENV, "http://127.0.0.1:38001/")
    monkeypatch.setenv(CONSUMER_BASE_URL_ENV, "http://127.0.0.1:38001/")
    monkeypatch.setenv(ALLOW_INSECURE_TEST_ENDPOINTS_ENV, "true")

    client = airthings_cloud_client_from_environment()

    assert client.accounts_base_url == "http://127.0.0.1:38001"
    assert client.consumer_base_url == "http://127.0.0.1:38001"


def test_test_opt_in_still_rejects_non_loopback_override(monkeypatch) -> None:
    monkeypatch.setenv(ACCOUNTS_BASE_URL_ENV, "https://accounts.example.test/")
    monkeypatch.setenv(CONSUMER_BASE_URL_ENV, "https://consumer.example.test/")
    monkeypatch.setenv(ALLOW_INSECURE_TEST_ENDPOINTS_ENV, "true")

    with pytest.raises(ValueError, match="isolated loopback fixture"):
        airthings_cloud_client_from_environment()


@pytest.mark.asyncio
async def test_list_devices_and_latest_sample_mapping() -> None:
    seen_requests: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((request.method, request.url.path, request.url.query.decode()))
        if request.url.path == "/v1/token":
            payload = request.read().decode("utf-8")
            assert "read:device:current_values" in payload
            return httpx.Response(
                200,
                json={
                    "access_token": "token-1",
                    "expires_in": 3600,
                },
            )
        if request.url.path == "/v1/accounts":
            return httpx.Response(
                200,
                json={
                    "accounts": [
                        {
                            "id": "account-1",
                        }
                    ]
                },
            )
        if request.url.path == "/v1/accounts/account-1/devices":
            return httpx.Response(
                200,
                json={
                    "devices": [
                        {
                            "serialNumber": "2930046980",
                            "name": "Basement Wave Plus",
                            "type": "WAVE_PLUS",
                            "sensors": ["radonShortTermAvg", "temp", "humidity", "co2", "voc", "pressure"],
                        }
                    ]
                },
            )
        if request.url.path == "/v1/accounts/account-1/sensors":
            assert request.url.params.get("sn") == "2930046980"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "serialNumber": "2930046980",
                            "recorded": datetime(2026, 4, 18, 18, 30, tzinfo=UTC).isoformat(),
                            "batteryPercentage": 94,
                            "sensors": [
                                {"sensorType": "radonShortTermAvg", "value": 61, "unit": "Bq/m3"},
                                {"sensorType": "temp", "value": 21.4, "unit": "C"},
                                {"sensorType": "humidity", "value": 44, "unit": "%"},
                                {"sensorType": "co2", "value": 812, "unit": "ppm"},
                                {"sensorType": "voc", "value": 88, "unit": "ppb"},
                                {"sensorType": "pressure", "value": 1011.5, "unit": "hPa"},
                            ],
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://example.test") as http_client:
        client = AirthingsCloudClient(
            accounts_base_url="https://example.test",
            consumer_base_url="https://example.test",
            http_client=http_client,
        )
        credentials = AirthingsCredentials(client_id="client-1", client_secret="secret-1")

        devices = await client.list_devices(credentials, account_id="account-1")
        sample = await client.latest_sample(
            credentials=credentials,
            account_id="account-1",
            serial_number="2930046980",
        )

    assert len(devices) == 1
    assert devices[0].model_name == "Airthings Wave Plus"
    assert sample.metrics["radon_short_term_bqm3"] == 61.0
    assert sample.metrics["co2_ppm"] == 812.0
    assert sample.metrics["battery_percent"] == 94
    assert seen_requests == [
        ("POST", "/v1/token", ""),
        ("GET", "/v1/accounts", ""),
        ("GET", "/v1/accounts/account-1/devices", ""),
        ("GET", "/v1/accounts/account-1/sensors", "sn=2930046980&pageNumber=1"),
    ]


@pytest.mark.asyncio
async def test_token_rejection_raises_auth_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_client"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://example.test") as http_client:
        client = AirthingsCloudClient(
            accounts_base_url="https://example.test",
            consumer_base_url="https://example.test",
            http_client=http_client,
        )
        with pytest.raises(AirthingsCloudAuthError):
            await client.list_devices(
                AirthingsCredentials(client_id="client-1", client_secret="secret-1"),
                account_id="account-1",
            )


@pytest.mark.asyncio
async def test_latest_sample_404_raises_request_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/token":
            return httpx.Response(200, json={"access_token": "token-1", "expires_in": 3600})
        if request.url.path == "/v1/accounts":
            return httpx.Response(200, json={"accounts": [{"id": "account-1"}]})
        return httpx.Response(200, json={"results": []})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://example.test") as http_client:
        client = AirthingsCloudClient(
            accounts_base_url="https://example.test",
            consumer_base_url="https://example.test",
            http_client=http_client,
        )
        with pytest.raises(AirthingsCloudRequestError):
            await client.latest_sample(
                credentials=AirthingsCredentials(client_id="client-1", client_secret="secret-1"),
                account_id="account-1",
                serial_number="missing-serial",
            )


@pytest.mark.asyncio
async def test_secret_rotation_uses_distinct_token_and_account_cache_entries() -> None:
    token_requests = 0
    account_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal token_requests, account_requests
        if request.url.path == "/v1/token":
            token_requests += 1
            return httpx.Response(
                200,
                json={"access_token": f"token-{token_requests}", "expires_in": 3600},
            )
        if request.url.path == "/v1/accounts":
            account_requests += 1
            return httpx.Response(200, json={"accounts": [{"id": f"account-{account_requests}"}]})
        if request.url.path.endswith("/devices"):
            return httpx.Response(200, json={"devices": []})
        raise AssertionError(f"Unexpected request: {request.url}")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://example.test") as http_client:
        client = AirthingsCloudClient(
            accounts_base_url="https://example.test",
            consumer_base_url="https://example.test",
            http_client=http_client,
        )
        await client.list_devices(
            AirthingsCredentials("shared-client", "old-secret"), account_id="account-1"
        )
        await client.list_devices(
            AirthingsCredentials("shared-client", "new-secret"), account_id="account-2"
        )

    assert token_requests == 2
    assert account_requests == 2


@pytest.mark.asyncio
async def test_upstream_error_body_is_not_exposed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/token":
            return httpx.Response(
                500,
                text="upstream-secret-body",
            )
        raise AssertionError(f"Unexpected request: {request.url}")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport, base_url="https://example.test") as http_client:
        client = AirthingsCloudClient(
            accounts_base_url="https://example.test",
            consumer_base_url="https://example.test",
            retry_attempts=1,
            http_client=http_client,
        )
        with pytest.raises(AirthingsCloudRequestError) as exc_info:
            await client.list_devices(
                AirthingsCredentials("client-1", "secret-1"), account_id="account-1"
            )


@pytest.mark.asyncio
async def test_multiple_accounts_require_exact_selected_account() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/token":
            return httpx.Response(200, json={"access_token": "canary-token", "expires_in": 3600})
        if request.url.path == "/v1/accounts":
            return httpx.Response(200, json={"accounts": [{"id": "a"}, {"id": "b"}]})
        raise AssertionError("device endpoint must not be called for an unknown selection")

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = AirthingsCloudClient(
            accounts_base_url="https://example.test",
            consumer_base_url="https://example.test",
            http_client=http_client,
        )
        with pytest.raises(AirthingsCloudAuthError) as exc_info:
            await client.list_devices(
                AirthingsCredentials("canary-client", "canary-secret"),
                account_id="not-owned",
            )

    rendered = str(exc_info.value)
    assert "canary" not in rendered
    assert "not-owned" not in rendered

    assert str(exc_info.value) == (
        "The selected Airthings account is not accessible with these credentials."
    )


@pytest.mark.asyncio
async def test_latest_sample_follows_bounded_provider_pagination() -> None:
    requested_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 3600})
        if request.url.path == "/v1/accounts":
            return httpx.Response(200, json={"accounts": [{"id": "account-1"}]})
        if request.url.path.endswith("/sensors"):
            page = int(request.url.params["pageNumber"])
            requested_pages.append(page)
            if page == 1:
                return httpx.Response(200, json={"results": [], "hasNext": True, "totalPages": 2})
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "serialNumber": "device-1",
                            "recorded": "2026-11-16T12:00:00+00:00",
                            "sensors": [{"sensorType": "temp", "value": 21.0}],
                        }
                    ],
                    "hasNext": False,
                    "totalPages": 2,
                },
            )
        raise AssertionError(request.url)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = AirthingsCloudClient(
            accounts_base_url="https://example.test",
            consumer_base_url="https://example.test",
            http_client=http_client,
        )
        sample = await client.latest_sample(
            credentials=AirthingsCredentials("client", "secret"),
            account_id="account-1",
            serial_number="device-1",
        )

    assert requested_pages == [1, 2]
    assert sample.metrics["temperature_c"] == 21.0


@pytest.mark.asyncio
async def test_latest_sample_rejects_unbounded_pagination() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 3600})
        if request.url.path == "/v1/accounts":
            return httpx.Response(200, json={"accounts": [{"id": "account-1"}]})
        return httpx.Response(200, json={"results": [], "hasNext": True, "totalPages": 21})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = AirthingsCloudClient(
            accounts_base_url="https://example.test",
            consumer_base_url="https://example.test",
            http_client=http_client,
        )
        with pytest.raises(AirthingsCloudRequestError, match="bounded page limit"):
            await client.latest_sample(
                credentials=AirthingsCredentials("client", "secret"),
                account_id="account-1",
                serial_number="device-1",
            )


@pytest.mark.asyncio
async def test_provider_rate_limit_header_controls_jittered_retry(monkeypatch) -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                429,
                headers={
                    "X-RateLimit-Retry-After": "7",
                    "Retry-After": "1",
                },
            )
        return httpx.Response(200, json={"ok": True})

    async def capture_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("piphi_network_airthings.cloud.client.random.uniform", lambda _a, _b: 1.05)
    monkeypatch.setattr("piphi_network_airthings.cloud.client.asyncio.sleep", capture_sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = AirthingsCloudClient(http_client=http_client, retry_attempts=2)
        response = await client._request("GET", "https://example.test/rate-limited")

    assert response.status_code == 200
    assert sleeps == pytest.approx([7.35])


@pytest.mark.asyncio
async def test_long_retry_after_fails_without_spending_more_quota(monkeypatch) -> None:
    attempts = 0
    sleeps: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            429,
            headers={
                "X-RateLimit-Retry-After": "600",
                "X-RateLimit-Remaining": "0",
            },
        )

    async def capture_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr("piphi_network_airthings.cloud.client.asyncio.sleep", capture_sleep)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = AirthingsCloudClient(http_client=http_client, retry_attempts=3)
        with pytest.raises(AirthingsCloudRateLimitError) as exc_info:
            await client._request("GET", "https://example.test/rate-limited")

    assert attempts == 1
    assert sleeps == []
    assert exc_info.value.retry_after_seconds == 600
    assert exc_info.value.quota_remaining == 0


@pytest.mark.asyncio
async def test_missing_selected_sensor_record_has_device_removed_semantics() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 3600})
        if request.url.path == "/v1/accounts":
            return httpx.Response(200, json={"accounts": [{"id": "account-1"}]})
        return httpx.Response(200, json={"results": [], "hasNext": False})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = AirthingsCloudClient(
            accounts_base_url="https://example.test",
            consumer_base_url="https://example.test",
            http_client=http_client,
        )
        with pytest.raises(AirthingsCloudDeviceRemovedError):
            await client.latest_sample(
                credentials=AirthingsCredentials("client", "secret"),
                account_id="account-1",
                serial_number="removed-device",
            )
