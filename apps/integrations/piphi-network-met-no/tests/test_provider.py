from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from hypothesis import given, strategies as st

from piphi_network_met_no.provider import MIN_POLL_SECONDS, USER_AGENT, MetNoClient, ProviderError, canonical_location, location_id, normalize, retry_deadline

PAYLOAD = json.loads((Path(__file__).parent / "fixtures/locationforecast-complete.json").read_text())
SCHEMA_MATRIX = json.loads((Path(__file__).parent / "fixtures/locationforecast-schema-matrix.json").read_text())
TIMEZONE_MATRIX = json.loads((Path(__file__).parent / "fixtures/timezone-interval-matrix.json").read_text())
NOW = datetime(2026, 3, 29, 1, 30, tzinfo=UTC)


def matrix_payload(case: dict[str, object]) -> dict[str, object]:
    payload = deepcopy(PAYLOAD)

    def parent_for(path: str) -> tuple[object, str]:
        parts = path.split(".")
        parent: object = payload
        for part in parts[:-1]:
            parent = parent[int(part)] if isinstance(parent, list) else parent[part]
        return parent, parts[-1]

    for path, value in case.get("set", {}).items():
        parent, key = parent_for(path)
        if isinstance(parent, list):
            parent[int(key)] = value
        else:
            parent[key] = value
    for path in case.get("delete", []):
        parent, key = parent_for(path)
        if isinstance(parent, list):
            del parent[int(key)]
        else:
            parent.pop(key, None)
    return payload


@pytest.mark.asyncio
async def test_identification_coordinates_etag_304_and_cache_floor() -> None:
    requests: list[httpx.Request] = []
    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(200, json=PAYLOAD, headers={"ETag": '"forecast-v1"', "Last-Modified": "Sun, 29 Mar 2026 01:00:00 GMT"})
        return httpx.Response(304, headers={"ETag": '"forecast-v1"'})
    client = MetNoClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    first = await client.fetch(latitude=59.9139123, longitude=10.7522123, elevation_m=23, now=NOW)
    assert first.next_fetch_at == NOW + timedelta(seconds=MIN_POLL_SECONDS)
    assert requests[0].headers["User-Agent"] == USER_AGENT
    assert dict(requests[0].url.params) == {"lat":"59.9139", "lon":"10.7522", "altitude":"23"}
    second = await client.fetch(latitude=59.9139, longitude=10.7522, elevation_m=23, cached={"payload": PAYLOAD, "etag": first.etag, "last_modified": first.last_modified}, now=NOW + timedelta(hours=3))
    assert second.not_modified and second.payload == PAYLOAD
    assert requests[1].headers["If-None-Match"] == '"forecast-v1"'
    assert requests[1].headers["If-Modified-Since"] == "Sun, 29 Mar 2026 01:00:00 GMT"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,kind", [(400,"bad_request"),(403,"forbidden"),(429,"rate_limited"),(500,"server_error"),(503,"server_error")])
async def test_http_failures_are_typed(status: int, kind: str) -> None:
    client = MetNoClient(httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(status, headers={"Retry-After":"120"}))))
    with pytest.raises(ProviderError, match=kind) as raised:
        await client.fetch(latitude=1, longitude=2, elevation_m=3, now=NOW)
    assert raised.value.status == status


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
async def test_transport_failures_are_typed(
    failure: type[httpx.HTTPError],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise failure("provider unavailable", request=request)

    client = MetNoClient(
        httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )

    with pytest.raises(ProviderError, match="transport") as raised:
        await client.fetch(latitude=1, longitude=2, elevation_m=3, now=NOW)

    assert raised.value.status is None


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"not-json", b"[]", b"{}", b'{"properties":{"timeseries":[]}}'])
async def test_malformed_responses_fail_closed(body: bytes) -> None:
    client = MetNoClient(httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=body, headers={"Content-Type":"application/json"}))))
    with pytest.raises(ProviderError):
        await client.fetch(latitude=1, longitude=2, elevation_m=3, now=NOW)


@pytest.mark.asyncio
async def test_304_recovers_corrupted_cached_payload_unconditionally() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(304)
        return httpx.Response(200, json=PAYLOAD, headers={"ETag": '"forecast-v2"'})

    client = MetNoClient(
        httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )

    result = await client.fetch(
        latitude=1,
        longitude=2,
        elevation_m=3,
        cached={"payload": {}, "etag": '"forecast-v1"'},
        now=NOW,
    )

    assert result.payload == PAYLOAD
    assert result.etag == '"forecast-v2"'
    assert result.not_modified is False
    assert requests[0].headers["If-None-Match"] == '"forecast-v1"'
    assert "If-None-Match" not in requests[1].headers
    assert "If-Modified-Since" not in requests[1].headers


@pytest.mark.asyncio
async def test_corrupted_cache_fails_closed_if_unconditional_retry_is_also_304() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(304)

    client = MetNoClient(httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    with pytest.raises(ProviderError, match="cold_304") as raised:
        await client.fetch(
            latitude=1,
            longitude=2,
            elevation_m=3,
            cached={"payload": {}, "etag": '"forecast-v1"'},
            now=NOW,
        )

    assert raised.value.status == 304
    assert len(requests) == 2
    assert "If-None-Match" not in requests[1].headers


@pytest.mark.parametrize("case", SCHEMA_MATRIX["accepted"], ids=lambda case: case["name"])
def test_schema_drift_and_partial_series_matrix_accepts_compatible_payloads(case: dict[str, object]) -> None:
    payload = matrix_payload(case)
    result = normalize(payload, "Europe/Oslo", NOW)

    assert result["current"]["source_time"].endswith("Z")
    assert result["hourly_forecast"]
    assert all(item["interval_start"] < item["interval_end"] for item in result["hourly_forecast"])


@pytest.mark.parametrize("case", SCHEMA_MATRIX["rejected"], ids=lambda case: case["name"])
def test_schema_drift_matrix_rejects_structurally_unsafe_payloads(case: dict[str, object]) -> None:
    with pytest.raises(ProviderError, match="malformed_payload"):
        from piphi_network_met_no.provider import validate_payload

        validate_payload(matrix_payload(case))


def test_partial_fields_dst_and_interval_invariants() -> None:
    result = normalize(PAYLOAD, "Europe/Oslo", NOW)
    assert result["current"]["temperature_c"] == 4.0
    assert "pressure_hpa" not in result["current"]
    assert len(result["hourly_forecast"]) == 5
    intervals = [(datetime.fromisoformat(x["interval_start"].replace("Z", "+00:00")), datetime.fromisoformat(x["interval_end"].replace("Z", "+00:00"))) for x in result["hourly_forecast"]]
    assert all(start < end for start, end in intervals)
    assert all(left[1] == right[0] for left, right in zip(intervals, intervals[1:]))
    assert result["daily_forecast"][0]["date"] == "2026-03-29"
    assert result["daily_forecast"][0]["temperature_low_c"] == 2.0


def test_six_hour_aggregates_are_not_fabricated_as_hourly_precipitation() -> None:
    payload = {
        "properties": {
            "meta": {"updated_at": "2026-01-01T00:00:00Z"},
            "timeseries": [
                {
                    "time": f"2026-01-01T0{hour}:00:00Z",
                    "data": {
                        "instant": {"details": {"air_temperature": float(hour)}},
                        "next_6_hours": {
                            "summary": {"symbol_code": "rain"},
                            "details": {
                                "precipitation_amount": 6.0,
                                "probability_of_precipitation": 80.0,
                            },
                        },
                    },
                }
                for hour in range(2)
            ],
        }
    }

    result = normalize(payload, "UTC", datetime(2026, 1, 1, tzinfo=UTC))

    assert result["current"]["condition"] == "rain"
    assert all(
        "precipitation_mm" not in item
        and "precipitation_probability_percent" not in item
        for item in result["hourly_forecast"]
    )
    assert "precipitation_mm" not in result["daily_forecast"][0]


def test_dst_fall_back_keeps_repeated_local_hour_as_distinct_intervals() -> None:
    payload = {
        "properties": {
            "timeseries": [
                {
                    "time": stamp,
                    "data": {
                        "instant": {"details": {"air_temperature": temperature}},
                        "next_1_hours": {
                            "details": {"precipitation_amount": 1.0}
                        },
                    },
                }
                for stamp, temperature in [
                    ("2026-10-24T23:00:00Z", 0.0),
                    ("2026-10-25T00:00:00Z", 1.0),
                    ("2026-10-25T01:00:00Z", 2.0),
                    ("2026-10-25T02:00:00Z", 3.0),
                ]
            ]
        }
    }

    result = normalize(
        payload,
        "Europe/Oslo",
        datetime(2026, 10, 25, 1, tzinfo=UTC),
    )

    starts = [item["interval_start"] for item in result["hourly_forecast"]]
    assert starts == [
        "2026-10-24T23:00:00Z",
        "2026-10-25T00:00:00Z",
        "2026-10-25T01:00:00Z",
        "2026-10-25T02:00:00Z",
    ]
    assert result["daily_forecast"] == [
        {
            "date": "2026-10-25",
            "temperature_high_c": 3.0,
            "temperature_low_c": 0.0,
            "source_interval_start": "2026-10-24T23:00:00Z",
            "source_interval_end": "2026-10-25T03:00:00Z",
            "precipitation_mm": 4.0,
        }
    ]


@pytest.mark.parametrize("case", TIMEZONE_MATRIX, ids=lambda case: case["name"])
def test_timezone_matrix_preserves_utc_intervals_and_local_calendar_grouping(case: dict[str, object]) -> None:
    starts = case["starts"]
    payload = {
        "properties": {
            "timeseries": [
                {
                    "time": stamp,
                    "data": {
                        "instant": {"details": {"air_temperature": float(index)}},
                        "next_1_hours": {"details": {"precipitation_amount": 1.0}},
                    },
                }
                for index, stamp in enumerate(starts)
            ]
        }
    }
    now = datetime.fromisoformat(starts[0].replace("Z", "+00:00"))
    result = normalize(payload, case["timezone"], now)
    hourly = result["hourly_forecast"]
    intervals = [
        (
            datetime.fromisoformat(item["interval_start"].replace("Z", "+00:00")),
            datetime.fromisoformat(item["interval_end"].replace("Z", "+00:00")),
        )
        for item in hourly
    ]
    local_hours = [
        start.astimezone(ZoneInfo(case["timezone"])).strftime("%Y-%m-%dT%H:%M%z")
        for start, _end in intervals
    ]

    assert [item["interval_start"] for item in hourly] == starts
    assert local_hours == case["local_hours"]
    assert all(end - start == timedelta(hours=1) for start, end in intervals)
    assert all(left[1] == right[0] for left, right in zip(intervals, intervals[1:]))
    expected_dates = {value[:10] for value in case["local_hours"]}
    assert {item["date"] for item in result["daily_forecast"]} == expected_dates
    assert sum(item["precipitation_mm"] for item in result["daily_forecast"]) == 4.0


@given(st.floats(min_value=-90, max_value=90, allow_nan=False, allow_infinity=False), st.floats(min_value=-180, max_value=180, allow_nan=False, allow_infinity=False), st.integers(-500, 9000))
def test_coordinate_identity_is_stable_and_wire_safe(lat: float, lon: float, elevation: int) -> None:
    canonical = canonical_location(lat, lon, elevation)
    assert len(canonical[0].partition(".")[2]) <= 4 and len(canonical[1].partition(".")[2]) <= 4
    assert location_id(lat, lon, elevation) == location_id(float(canonical[0]), float(canonical[1]), elevation)


def test_retry_is_bounded_and_honors_retry_after() -> None:
    deadline = retry_deadline({"Retry-After":"600"}, NOW, 1, jitter=lambda _a, _b: 0)
    assert deadline == NOW + timedelta(hours=3, minutes=1)
    capped = retry_deadline({}, NOW, 99, jitter=lambda _a, _b: 0)
    assert capped == NOW + timedelta(hours=4)


def test_retry_honors_http_dates_and_ignores_invalid_values() -> None:
    retry_at = NOW + timedelta(hours=5)
    expires_at = NOW + timedelta(hours=6)

    assert retry_deadline(
        {"Retry-After": format_datetime(retry_at)},
        NOW,
        1,
        jitter=lambda _a, _b: 0,
    ) == retry_at
    assert retry_deadline(
        {"Retry-After": "not-a-date", "Expires": format_datetime(expires_at)},
        NOW,
        1,
        jitter=lambda _a, _b: 0,
    ) == expires_at
