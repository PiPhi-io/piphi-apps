from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

ENDPOINT = "https://api.met.no/weatherapi/locationforecast/2.0/complete"
USER_AGENT = "piphi-network-met-no/0.1.1 https://github.com/PiPhi-io/piphi-apps"
MIN_POLL_SECONDS = 10_800
MAX_RETRY_SECONDS = 3_600


class ProviderError(RuntimeError):
    def __init__(self, kind: str, status: int | None = None, headers: Mapping[str, str] | None = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.status = status
        self.headers = dict(headers or {})


@dataclass(frozen=True)
class FetchResult:
    payload: dict[str, Any]
    etag: str | None
    last_modified: str | None
    next_fetch_at: datetime
    not_modified: bool = False
    deprecated: bool = False


def canonical_location(latitude: float, longitude: float, elevation_m: int) -> tuple[str, str, str]:
    def coordinate(value: float) -> str:
        rendered = f"{round(value, 4):.4f}".rstrip("0").rstrip(".")
        return "0" if rendered in {"-0", ""} else rendered
    return coordinate(latitude), coordinate(longitude), str(int(elevation_m))


def location_id(latitude: float, longitude: float, elevation_m: int) -> str:
    key = ":".join(canonical_location(latitude, longitude, elevation_m))
    return f"met-no-{hashlib.sha256(key.encode()).hexdigest()[:16]}"


def _http_date(value: str | None) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(value) if value else None
        return parsed.astimezone(UTC) if parsed and parsed.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def retry_deadline(headers: Mapping[str, str], now: datetime, failures: int, jitter: Callable[[float, float], float] = random.uniform) -> datetime:
    retry = headers.get("Retry-After")
    explicit: datetime | None = None
    if retry and retry.isascii() and retry.isdecimal():
        explicit = now + timedelta(seconds=min(int(retry), 86_400))
    else:
        explicit = _http_date(retry)
    base = min(MAX_RETRY_SECONDS, 60 * 2 ** min(max(failures - 1, 0), 6))
    bounded = now + timedelta(seconds=MIN_POLL_SECONDS + base + jitter(0, base * 0.1))
    return max(bounded, explicit or now, _http_date(headers.get("Expires")) or now)


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def validate_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ProviderError("malformed_payload")
    properties = payload.get("properties")
    series = properties.get("timeseries") if isinstance(properties, dict) else None
    if not isinstance(series, list) or not series:
        raise ProviderError("malformed_payload")
    previous: datetime | None = None
    for item in series:
        try:
            stamp = datetime.fromisoformat(item["time"].replace("Z", "+00:00"))
            details = item["data"]["instant"]["details"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError("malformed_payload") from exc
        if stamp.tzinfo is None or not isinstance(details, dict) or (previous and stamp <= previous):
            raise ProviderError("malformed_payload")
        previous = stamp
        for value in details.values():
            if isinstance(value, (int, float)) and _finite(value) is None:
                raise ProviderError("malformed_payload")
    return payload


class MetNoClient:
    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self.client = client or httpx.AsyncClient(timeout=httpx.Timeout(20), follow_redirects=True)

    async def fetch(self, *, latitude: float, longitude: float, elevation_m: int, cached: dict[str, Any] | None = None, now: datetime | None = None) -> FetchResult:
        now = now or datetime.now(UTC)
        lat, lon, altitude = canonical_location(latitude, longitude, elevation_m)
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json", "Accept-Encoding": "gzip, deflate"}
        if cached and cached.get("etag"):
            headers["If-None-Match"] = str(cached["etag"])
        if cached and cached.get("last_modified"):
            headers["If-Modified-Since"] = str(cached["last_modified"])
        response = await self._get({"lat": lat, "lon": lon, "altitude": altitude}, headers)
        if response.status_code == 304:
            if not cached or not isinstance(cached.get("payload"), dict):
                response = await self._get(
                    {"lat": lat, "lon": lon, "altitude": altitude},
                    {key: value for key, value in headers.items() if not key.startswith("If-")},
                )
                if response.status_code == 304:
                    raise ProviderError("cold_304", 304, response.headers)
                payload, not_modified = self._payload_from_full_response(response)
                return self._result(response, payload, cached, now, not_modified)
            try:
                payload = validate_payload(cached["payload"])
            except ProviderError:
                response = await self._get(
                    {"lat": lat, "lon": lon, "altitude": altitude},
                    {key: value for key, value in headers.items() if not key.startswith("If-")},
                )
                if response.status_code == 304:
                    raise ProviderError("cold_304", 304, response.headers)
                payload, not_modified = self._payload_from_full_response(response)
                return self._result(response, payload, cached, now, not_modified)
            not_modified = True
        else:
            payload, not_modified = self._payload_from_full_response(response)
        return self._result(response, payload, cached, now, not_modified)

    async def _get(self, params: dict[str, str], headers: dict[str, str]) -> httpx.Response:
        try:
            return await self.client.get(ENDPOINT, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError("transport") from exc

    @staticmethod
    def _payload_from_full_response(response: httpx.Response) -> tuple[dict[str, Any], bool]:
        if response.status_code not in (200, 203):
            kind = "rate_limited" if response.status_code == 429 else "forbidden" if response.status_code == 403 else "bad_request" if response.status_code == 400 else "server_error" if response.status_code >= 500 else "http_error"
            raise ProviderError(kind, response.status_code, response.headers)
        try:
            return validate_payload(response.json()), False
        except (ValueError, UnicodeError) as exc:
            raise ProviderError("malformed_json", response.status_code) from exc

    @staticmethod
    def _result(response: httpx.Response, payload: dict[str, Any], cached: dict[str, Any] | None, now: datetime, not_modified: bool) -> FetchResult:
        floor = now + timedelta(seconds=MIN_POLL_SECONDS)
        next_fetch = max(floor, _http_date(response.headers.get("Expires")) or now)
        return FetchResult(payload, response.headers.get("ETag") or (cached or {}).get("etag"), response.headers.get("Last-Modified") or (cached or {}).get("last_modified"), next_fetch, not_modified, response.status_code == 203)


def normalize(payload: dict[str, Any], timezone: str, now: datetime | None = None) -> dict[str, Any]:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    try:
        zone = ZoneInfo(timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("unknown IANA timezone") from exc
    properties = payload["properties"]
    rows: list[tuple[datetime, dict[str, Any]]] = []
    for item in properties["timeseries"]:
        stamp = datetime.fromisoformat(item["time"].replace("Z", "+00:00")).astimezone(UTC)
        rows.append((stamp, item["data"]))
    current_stamp, current_data = max((row for row in rows if row[0] <= now), default=rows[0])
    instant = current_data["instant"]["details"]
    period = current_data.get("next_1_hours") or current_data.get("next_6_hours") or current_data.get("next_12_hours") or {}
    summary = period.get("summary") if isinstance(period, dict) else {}
    current_map = {
        "temperature_c": "air_temperature", "pressure_hpa": "air_pressure_at_sea_level", "humidity_percent": "relative_humidity",
        "wind_speed_m_s": "wind_speed", "wind_direction_deg": "wind_from_direction", "wind_gust_m_s": "wind_speed_of_gust",
        "cloud_cover_percent": "cloud_area_fraction", "dew_point_c": "dew_point_temperature", "uv_index": "ultraviolet_index_clear_sky",
    }
    current = {name: value for name, source in current_map.items() if (value := _finite(instant.get(source))) is not None}
    if isinstance(summary, dict) and isinstance(summary.get("symbol_code"), str):
        current["condition"] = summary["symbol_code"]
    current["source_time"] = current_stamp.isoformat().replace("+00:00", "Z")
    all_intervals: list[dict[str, Any]] = []
    for index, (stamp, data) in enumerate(rows):
        details = data["instant"]["details"]
        one_hour = data.get("next_1_hours")
        next_period = one_hour or data.get("next_6_hours") or data.get("next_12_hours") or {}
        interval_end = rows[index + 1][0] if index + 1 < len(rows) else stamp + timedelta(hours=1)
        item: dict[str, Any] = {"interval_start": stamp.isoformat().replace("+00:00", "Z"), "interval_end": interval_end.isoformat().replace("+00:00", "Z")}
        for name, source in current_map.items():
            if (value := _finite(details.get(source))) is not None:
                item[name] = value
        period_details = one_hour.get("details", {}) if isinstance(one_hour, dict) else {}
        period_summary = next_period.get("summary", {}) if isinstance(next_period, dict) else {}
        if (value := _finite(period_details.get("precipitation_amount"))) is not None:
            item["precipitation_mm"] = value
        if (value := _finite(period_details.get("probability_of_precipitation"))) is not None:
            item["precipitation_probability_percent"] = value
        if isinstance(period_summary.get("symbol_code"), str):
            item["condition"] = period_summary["symbol_code"]
        all_intervals.append(item)
    hourly = all_intervals[:49]
    grouped: dict[date, list[dict[str, Any]]] = {}
    for item in all_intervals:
        stamp = datetime.fromisoformat(item["interval_start"].replace("Z", "+00:00"))
        grouped.setdefault(stamp.astimezone(zone).date(), []).append(item)
    daily: list[dict[str, Any]] = []
    for local_day, items in grouped.items():
        temperatures = [x["temperature_c"] for x in items if "temperature_c" in x]
        precipitation = [x["precipitation_mm"] for x in items if "precipitation_mm" in x]
        if not temperatures:
            continue
        daily_item: dict[str, Any] = {
            "date": local_day.isoformat(), "temperature_high_c": max(temperatures), "temperature_low_c": min(temperatures),
            "source_interval_start": items[0]["interval_start"], "source_interval_end": items[-1]["interval_end"],
            **({"condition": next((x["condition"] for x in items if "condition" in x), None)} if any("condition" in x for x in items) else {}),
        }
        if precipitation:
            daily_item["precipitation_mm"] = round(sum(precipitation), 3)
        daily.append(daily_item)
    updated = properties.get("meta", {}).get("updated_at")
    return {"current": current, "hourly_forecast": hourly, "daily_forecast": daily, "source_updated_at": updated}
