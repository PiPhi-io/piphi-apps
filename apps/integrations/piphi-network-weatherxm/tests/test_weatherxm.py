from __future__ import annotations

import json
from typing import Any
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from piphi_network_weatherxm import weatherxm
from piphi_network_weatherxm.schemas import DeviceConfig
from piphi_network_weatherxm.weatherxm import (
    WeatherXMClient,
    WeatherXMError,
    device_quality,
    device_display_name,
    has_credentials,
    is_placeholder_secret,
    normalize_current_weather,
    parse_source_timestamp,
    resolve_station_id,
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def response(payload: Any, *, status_code: int = 200) -> httpx.Response:
    return httpx.Response(status_code, json=payload)


class FakeAsyncClient:
    get_responses: list[httpx.Response] = []
    post_responses: list[httpx.Response] = []
    calls: list[dict[str, Any]] = []

    @classmethod
    def handle(cls, request: httpx.Request) -> httpx.Response:
        cls.calls.append({"method": request.method, "url": str(request.url),
                          "json": json.loads(request.content) if request.content else None})
        return (cls.post_responses if request.method == "POST" else cls.get_responses).pop(0)


@pytest.fixture
def fake_httpx(monkeypatch: pytest.MonkeyPatch) -> type[FakeAsyncClient]:
    FakeAsyncClient.get_responses = []
    FakeAsyncClient.post_responses = []
    FakeAsyncClient.calls = []
    client = httpx.AsyncClient
    monkeypatch.setattr(weatherxm.httpx, "AsyncClient", lambda **kwargs: client(
        transport=httpx.MockTransport(FakeAsyncClient.handle), **kwargs
    ))
    return FakeAsyncClient


def weather_payload(**overrides: Any) -> dict[str, Any]:
    current_weather = {
        "timestamp": "2026-05-11T10:00:00Z",
        "temperature": 21.5,
        "humidity": 48,
        "precipitation": 0.2,
        "wind_speed": 3.4,
        "wind_gust": 5.6,
        "wind_direction": 270,
        "pressure": 1015.2,
        "uv_index": 4,
        "feels_like": 20.8,
        "precipitation_accumulated": 1.2,
        "dew_point": 9.1,
        "solar_irradiance": 385.0,
    }
    current_weather.update(overrides)
    return {"id": "station-1", "current_weather": current_weather, "metrics": {"qod_score": 0.97}}


def test_normalize_current_weather_maps_full_weatherxm_payload() -> None:
    metrics, units, timestamp = normalize_current_weather(weather_payload())

    assert timestamp == "2026-05-11T10:00:00Z"
    assert metrics["temperature_c"] == 21.5
    assert metrics["humidity_percent"] == 48
    assert metrics["wind_direction_deg"] == 270
    assert "qod_score" not in metrics
    assert device_quality(weather_payload()) == 0.97
    assert units["pressure_hpa"] == "hPa"
    assert units["solar_irradiance_w_m2"] == "W/m2"


@pytest.mark.parametrize(
    ("weather_key", "capability_id", "unit", "value"),
    [
        ("temperature", "temperature_c", "C", 19.4),
        ("humidity", "humidity_percent", "%", 61),
        ("precipitation", "precipitation_mm", "mm", 0.4),
        ("wind_speed", "wind_speed_ms", "m/s", 2.8),
        ("wind_gust", "wind_gust_ms", "m/s", 7.1),
        ("wind_direction", "wind_direction_deg", "deg", 315),
        ("pressure", "pressure_hpa", "hPa", 1009.8),
        ("uv_index", "uv_index", "index", 6),
        ("feels_like", "feels_like_c", "C", 18.2),
        ("precipitation_accumulated", "precipitation_accumulated_mm", "mm", 3.5),
        ("dew_point", "dew_point_c", "C", 7.6),
        ("solar_irradiance", "solar_irradiance_w_m2", "W/m2", 512.3),
    ],
)
def test_normalize_current_weather_maps_each_supported_weather_field(
    weather_key: str,
    capability_id: str,
    unit: str,
    value: float | int,
) -> None:
    metrics, units, _timestamp = normalize_current_weather({"current_weather": {weather_key: value}})

    assert metrics == {capability_id: value}
    assert units == {capability_id: unit}


def test_normalize_current_weather_accepts_integer_zero_values() -> None:
    metrics, units, _timestamp = normalize_current_weather({"current_weather": {"precipitation": 0}})

    assert metrics == {"precipitation_mm": 0}
    assert units == {"precipitation_mm": "mm"}


@pytest.mark.parametrize("timestamp", ["2026-05-11T10:00:00Z", "", "local-time"])
def test_normalize_current_weather_returns_string_timestamps(timestamp: str) -> None:
    _metrics, _units, result = normalize_current_weather({"current_weather": {"timestamp": timestamp}})

    assert result == timestamp


@pytest.mark.parametrize("timestamp", [None, 1715421600, {"at": "now"}])
def test_normalize_current_weather_ignores_non_string_timestamps(timestamp: object) -> None:
    _metrics, _units, result = normalize_current_weather({"current_weather": {"timestamp": timestamp}})

    assert result is None


@pytest.mark.parametrize("payload", [{}, {"current_weather": None}, {"current_weather": []}])
def test_normalize_current_weather_handles_missing_or_invalid_weather_blocks(payload: dict[str, Any]) -> None:
    metrics, units, timestamp = normalize_current_weather(payload)

    assert metrics == {}
    assert units == {}
    assert timestamp is None


@pytest.mark.parametrize("value", [True, False, "23.1", None, {"value": 23.1}])
def test_normalize_current_weather_ignores_non_numeric_weather_values(value: object) -> None:
    metrics, units, _timestamp = normalize_current_weather({"current_weather": {"temperature": value}})

    assert metrics == {}
    assert units == {}


@pytest.mark.parametrize("qod_score", [0, 0.72, 1])
def test_quality_is_local_and_not_a_weather_measurement(qod_score: float | int) -> None:
    device = {"current_weather": {}, "metrics": {"qod_score": qod_score}}
    assert normalize_current_weather(device) == ({}, {}, None)
    assert device_quality(device) == qod_score


@pytest.mark.parametrize("qod_score", [True, "0.72", None, []])
def test_normalize_current_weather_ignores_non_numeric_qod_scores(qod_score: object) -> None:
    assert device_quality({"metrics": {"qod_score": qod_score}}) is None
    metrics, units, _timestamp = normalize_current_weather({"current_weather": {}, "metrics": {"qod_score": qod_score}})

    assert "qod_score" not in metrics
    assert "qod_score" not in units


@pytest.mark.parametrize("secret", [None, "", "change-me", "CHANGE-ME", " your-api-token ", "your-password"])
def test_is_placeholder_secret_recognizes_empty_and_scaffold_values(secret: str | None) -> None:
    assert is_placeholder_secret(secret)


@pytest.mark.parametrize("secret", ["token", "real-password", "weatherxm@example.com"])
def test_is_placeholder_secret_allows_real_values(secret: str) -> None:
    assert not is_placeholder_secret(secret)


def test_has_credentials_accepts_bearer_token() -> None:
    assert has_credentials(DeviceConfig(id="wxm", station_id="123", api_token="token"))


def test_has_credentials_accepts_username_password_pair() -> None:
    assert has_credentials(DeviceConfig(id="wxm", station_id="123", username="user@example.com", password="secret"))


@pytest.mark.parametrize(
    "config",
    [
        DeviceConfig(id="wxm", station_id="123", api_token="change-me"),
        DeviceConfig(id="wxm", station_id="123", username="user@example.com"),
        DeviceConfig(id="wxm", station_id="123", password="secret"),
        DeviceConfig(id="wxm", station_id="123", username="your-email@example.com", password="secret"),
    ],
)
def test_has_credentials_rejects_incomplete_or_placeholder_credentials(config: DeviceConfig) -> None:
    assert not has_credentials(config)


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (DeviceConfig(id="wxm", station_id="station-1", host="host-1"), "station-1"),
        (DeviceConfig(id="wxm", station_id="  station-2  "), "station-2"),
    ],
)
def test_resolve_station_id_uses_stable_identity_priority(config: DeviceConfig, expected: str) -> None:
    assert resolve_station_id(config) == expected


@pytest.mark.parametrize(
    ("device", "expected"),
    [
        ({"label": "Backyard", "name": "wxm-123", "address": "Athens"}, "Backyard"),
        ({"label": " ", "name": "wxm-123", "address": "Athens"}, "wxm-123"),
        ({"label": "", "name": "", "address": "Athens"}, "Athens"),
        ({}, "fallback"),
    ],
)
def test_device_display_name_prefers_human_fields(device: dict[str, Any], expected: str) -> None:
    assert device_display_name(device, "fallback") == expected


def test_client_strips_base_url_trailing_slashes() -> None:
    client = WeatherXMClient(api_token="token", base_url="https://api.weatherxm.com/api/v1/")

    assert client.base_url == "https://api.weatherxm.com/api/v1"


def test_client_treats_placeholder_credentials_as_missing() -> None:
    client = WeatherXMClient(api_token="change-me", username="your-email@example.com", password="your-password")

    assert client.api_token is None
    assert client.username is None
    assert client.password is None


@pytest.mark.anyio
async def test_client_devices_returns_list_payload(fake_httpx: type[FakeAsyncClient]) -> None:
    fake_httpx.get_responses = [response([{"id": "station-1"}])]

    assert await WeatherXMClient(api_token="token").devices() == [
        {"id": "station-1"}
    ]


@pytest.mark.anyio
async def test_client_devices_returns_empty_list_for_unexpected_payload(fake_httpx: type[FakeAsyncClient]) -> None:
    fake_httpx.get_responses = [response({"id": "station-1"})]

    assert await WeatherXMClient(api_token="token").devices() == []


@pytest.mark.anyio
async def test_client_device_returns_device_payload(fake_httpx: type[FakeAsyncClient]) -> None:
    fake_httpx.get_responses = [response({"id": "station-1", "label": "Backyard"})]

    result = await WeatherXMClient(api_token="token").device("station-1")

    assert result == {"id": "station-1", "label": "Backyard"}


@pytest.mark.anyio
async def test_client_device_falls_back_to_requested_station_id_for_unexpected_payload(
    fake_httpx: type[FakeAsyncClient],
) -> None:
    fake_httpx.get_responses = [response([{"id": "wrong-shape"}])]

    result = await WeatherXMClient(api_token="token").device("station-1")

    assert result == {"id": "station-1"}


@pytest.mark.anyio
async def test_client_resolve_device_uses_explicit_station_id(fake_httpx: type[FakeAsyncClient]) -> None:
    fake_httpx.get_responses = [response({"id": "station-2"})]

    result = await WeatherXMClient(api_token="token").resolve_device("station-2")

    assert result["id"] == "station-2"
    assert fake_httpx.calls[0]["url"] == "https://api.weatherxm.com/api/v1/me/devices/station-2"


@pytest.mark.anyio
async def test_client_resolve_device_requires_explicit_station(fake_httpx: type[FakeAsyncClient]) -> None:
    with pytest.raises(ValueError, match="station_id is required"):
        await WeatherXMClient(api_token="token").resolve_device()


@pytest.mark.anyio
async def test_client_keeps_poll_metadata_separate_from_weather(fake_httpx: type[FakeAsyncClient]) -> None:
    fake_httpx.get_responses = [response(weather_payload(temperature=22.2))]

    reading = await WeatherXMClient(api_token="token").latest_reading("station-1")

    assert not {"connected", "api_latency_ms", "qod_score"} & (reading.metrics.keys() | reading.units.keys())
    assert reading.metrics["temperature_c"] == 22.2
    assert isinstance(reading.latency_ms, int)
    assert reading.qod_score == 0.97
    assert reading.latest_timestamp == "2026-05-11T10:00:00Z"
    assert reading.observed_at.tzinfo is not None


@pytest.mark.parametrize("timestamp", ["", "local-time", "2026-05-11T10:00:00"])
def test_parse_source_timestamp_rejects_malformed_or_naive_values(timestamp: str) -> None:
    with pytest.raises(WeatherXMError, match="provider_contract"):
        parse_source_timestamp(timestamp)


@pytest.mark.parametrize("timestamp", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"])
def test_timestamp_outside_utc_range_is_a_provider_error(timestamp: str) -> None:
    with pytest.raises(WeatherXMError, match="provider_contract") as raised:
        parse_source_timestamp(timestamp)
    assert raised.value.category == "provider_contract"


def test_parse_source_timestamp_rejects_future_value() -> None:
    now = datetime(2026, 5, 11, 10, tzinfo=UTC)
    with pytest.raises(WeatherXMError, match="provider_contract"):
        parse_source_timestamp((now + timedelta(minutes=6)).isoformat(), now=now)


def test_parse_source_timestamp_normalizes_timezone_to_utc() -> None:
    parsed = parse_source_timestamp("2026-05-11T12:00:00+02:00", now=datetime(2026, 5, 11, 11, tzinfo=UTC))
    assert parsed == datetime(2026, 5, 11, 10, tzinfo=UTC)


@pytest.mark.anyio
async def test_client_headers_use_existing_bearer_token() -> None:
    headers = await WeatherXMClient(api_token="token")._headers()

    assert headers == {"accept": "application/json", "authorization": "Bearer token"}


@pytest.mark.anyio
async def test_client_headers_login_with_username_password_and_cache_token(fake_httpx: type[FakeAsyncClient]) -> None:
    fake_httpx.post_responses = [response({"token": "jwt-token"})]
    client = WeatherXMClient(username="user@example.com", password="secret")

    headers = await client._headers()

    assert headers["authorization"] == "Bearer jwt-token"
    assert client.api_token == "jwt-token"
    assert fake_httpx.calls[0]["method"] == "POST"
    assert fake_httpx.calls[0]["url"] == "https://api.weatherxm.com/api/v1/auth/login"
    assert fake_httpx.calls[0]["json"] == {"username": "user@example.com", "password": "secret"}


@pytest.mark.anyio
async def test_client_login_rejects_response_without_token(fake_httpx: type[FakeAsyncClient]) -> None:
    fake_httpx.post_responses = [response({"refreshToken": "refresh"})]
    client = WeatherXMClient(username="user@example.com", password="secret")

    with pytest.raises(ValueError, match="did not include a token"):
        await client._headers()


@pytest.mark.anyio
async def test_client_login_requires_token_or_username_password() -> None:
    client = WeatherXMClient()

    with pytest.raises(ValueError, match="require api_token"):
        await client._headers()
