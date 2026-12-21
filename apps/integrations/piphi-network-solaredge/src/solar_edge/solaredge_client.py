from __future__ import annotations

import datetime as dt
import json
import math
import os
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable, Protocol

import httpx
from pydantic import SecretStr

from .clock import SystemClock
from .schemas import DeviceConfig

OFFICIAL_BASE_URL = "https://monitoringapi.solaredge.com/v2"
BASE_URL_ENV = "PIPHI_SOLAREDGE_V2_BASE_URL"
MAX_POWER_AGE = dt.timedelta(minutes=20)
MAX_PAGES = 20
MAX_RECORDS = 1000


class SolarEdgeClientError(RuntimeError):
    """Base redacted provider error."""


class SolarEdgeAuthenticationError(SolarEdgeClientError):
    pass


class SolarEdgePermissionError(SolarEdgeClientError):
    """Authorization is valid but the selected site/scope/endpoint is denied."""


class SolarEdgeRateLimitError(SolarEdgeClientError):
    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class SolarEdgeRequestError(SolarEdgeClientError):
    pass


class SolarEdgeTransientError(SolarEdgeClientError):
    pass


class SolarEdgeContractError(SolarEdgeClientError):
    pass


@dataclass(frozen=True, slots=True)
class SolarEdgeDevice:
    serial_number: str
    device_type: str
    model: str | None = None


@dataclass(frozen=True, slots=True)
class SolarEdgeReading:
    site_id: int
    site_name: str
    site_status: str
    last_update: str | None
    unit: str
    production_power_w: float | None
    consumption_power_w: float | None
    grid_power_w: float | None
    battery_power_w: float | None
    battery_soc_percent: float | None
    today_energy_kwh: float | None = None
    month_energy_kwh: float | None = None
    year_energy_kwh: float | None = None
    lifetime_energy_kwh: float | None = None
    lifetime_revenue: float | None = None
    timezone: str | None = None
    source_interval_seconds: int = 900
    devices: tuple[SolarEdgeDevice, ...] = ()
    partial_failures: tuple[str, ...] = ()


class SolarEdgeClient(Protocol):
    async def authenticate(self, config: DeviceConfig) -> None: ...
    async def read(self, *, include_summary: bool) -> SolarEdgeReading: ...
    async def close(self) -> None: ...


TokenUpdate = Callable[[int, str, str, dt.datetime], Awaitable[None] | None]


class SolarEdgeV2Client:
    """Official SolarEdge V2 Site Access client; no V1 URL or API-key path exists."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        clock: Any | None = None,
        base_url: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        token_update: TokenUpdate | None = None,
        check_grant: Callable[..., None] | None = None,
        commit_rotation: Callable[[DeviceConfig, DeviceConfig], bool] | None = None,
    ) -> None:
        if any(value is not None and value.rstrip("/") != OFFICIAL_BASE_URL
               for value in (base_url, os.getenv(BASE_URL_ENV))):
            raise ValueError("SolarEdge API base URL must be the official V2 endpoint")
        self.base_url = OFFICIAL_BASE_URL
        self._http = http_client or httpx.AsyncClient(timeout=httpx.Timeout(15.0))
        self._owns_http = http_client is None
        self._clock = clock or SystemClock()
        self._client_id = client_id or os.getenv("PIPHI_SOLAREDGE_CLIENT_ID", "")
        self._client_secret = client_secret or os.getenv("PIPHI_SOLAREDGE_CLIENT_SECRET", "")
        self._token_update = token_update
        self._check_grant = check_grant
        self._commit_rotation = commit_rotation
        self._rotation_pending = False
        self._candidate_rotation = False
        self._config: DeviceConfig | None = None
        self._site_id = 0
        self._site_name = "SolarEdge site"
        self._site_status = "Unknown"
        self._timezone: str | None = None
        self._access_token = ""
        self._refresh_token = ""
        self._expires_at = dt.datetime.min.replace(tzinfo=dt.timezone.utc)
        self._devices: tuple[SolarEdgeDevice, ...] = ()

    @property
    def uncommitted_rotation(self) -> bool:
        return self._rotation_pending or self._candidate_rotation

    async def authenticate(self, config: DeviceConfig) -> None:
        if self._check_grant is not None:
            self._check_grant(config)
        self._config = config
        self._site_id = config.site_id
        self._access_token = config.secret_access_token()
        self._refresh_token = config.secret_refresh_token()
        self._expires_at = config.token_expires_at
        payload = await self._request("GET", f"/sites/{config.site_id}")
        site = payload.get("site") if isinstance(payload.get("site"), dict) else payload
        returned_id = site.get("id", site.get("siteId"))
        if returned_id is not None and int(returned_id) != config.site_id:
            raise SolarEdgeContractError("SolarEdge returned a different site than the selected OAuth grant.")
        self._site_name = str(site.get("name") or config.alias or f"SolarEdge site {config.site_id}")
        self._site_status = str(site.get("status") or "Unknown")
        self._timezone = _optional_text(site.get("timeZone") or site.get("timezone"))
        try:
            inventory = await self._request_pages(f"/sites/{config.site_id}/devices")
            self._devices = tuple(_parse_devices(inventory))
        except (SolarEdgeRequestError, SolarEdgePermissionError):
            # DEVICE_DATA is optional; SITE_DATA remains a useful complete site integration.
            self._devices = ()

    async def read(self, *, include_summary: bool) -> SolarEdgeReading:
        now = self._clock.now().astimezone(dt.timezone.utc)
        start = now - dt.timedelta(minutes=15)
        power = await self._request(
            "GET",
            f"/sites/{self._site_id}/power",
            params={"from": start.isoformat(), "to": now.isoformat()},
        )
        summary: dict[str, Any] = {}
        failures: list[str] = []
        if include_summary:
            try:
                summary = await self._request(
                    "GET", f"/sites/{self._site_id}/overview", params={"period": "DAY"}
                )
            except (SolarEdgeTransientError, SolarEdgeRateLimitError):
                failures.append("overview")
        metrics, observed_at = _power_metrics(power, now)
        overview = summary.get("overview") if isinstance(summary.get("overview"), dict) else summary
        reading = SolarEdgeReading(
            site_id=self._site_id,
            site_name=self._site_name,
            site_status=self._site_status,
            last_update=observed_at.isoformat(),
            unit="W",
            production_power_w=metrics.get("production"),
            consumption_power_w=metrics.get("consumption"),
            grid_power_w=metrics.get("grid"),
            battery_power_w=metrics.get("storage"),
            battery_soc_percent=_number(metrics.get("storage_soc")),
            today_energy_kwh=_energy_total(overview.get("production")),
            month_energy_kwh=None,
            year_energy_kwh=None,
            lifetime_energy_kwh=None,
            lifetime_revenue=None,
            timezone=self._timezone,
            devices=self._devices,
            partial_failures=tuple(failures),
        )
        validate_power(reading, self._clock.now())
        return reading

    async def _request(self, method: str, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self._rotation_pending or self._config is None:
            raise SolarEdgeAuthenticationError("SolarEdge authorization must be renewed.")
        if not path.startswith("/sites/") and path != "/oauth2/token":
            raise SolarEdgeRequestError("Unsupported SolarEdge V2 route.")
        if self._clock.now() >= self._expires_at - dt.timedelta(seconds=120):
            await self._refresh()
        response = await self._send(method, path, params=params)
        if response.status_code == 401 and path != "/oauth2/token":
            await self._refresh()
            response = await self._send(method, path, params=params)
        return _response_payload(response)

    async def _request_pages(self, path: str) -> dict[str, Any]:
        items: list[Any] = []
        token: str | None = None
        seen_tokens: set[str] = set()
        for _page in range(MAX_PAGES):
            params: dict[str, Any] = {"pageSize": 100}
            if token:
                params["pageToken"] = token
            payload = await self._request("GET", path, params=params)
            raw = payload.get("devices", [])
            if isinstance(raw, dict):
                page_items = raw.get("items") or raw.get("device") or []
                next_token = raw.get("nextPageToken") or payload.get("nextPageToken")
            else:
                page_items = raw
                next_token = payload.get("nextPageToken")
            if not isinstance(page_items, list):
                raise SolarEdgeContractError("SolarEdge inventory page has an invalid collection.")
            items.extend(page_items)
            if len(items) > MAX_RECORDS:
                raise SolarEdgeContractError("SolarEdge inventory exceeded the bounded record limit.")
            token = str(next_token or "") or None
            if token is None:
                return {"devices": items}
            if token in seen_tokens:
                raise SolarEdgeContractError("SolarEdge inventory repeated a pagination token.")
            seen_tokens.add(token)
        raise SolarEdgeContractError("SolarEdge inventory exceeded the bounded page limit.")

    async def _send(self, method: str, path: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        try:
            return await self._http.request(
                method,
                f"{self.base_url}{path}",
                params=params,
                headers={"Authorization": f"Bearer {self._access_token}", "Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise SolarEdgeTransientError("Could not reach the SolarEdge V2 API.") from exc

    async def _refresh(self) -> None:
        if self._rotation_pending or self._config is None or not self._client_id or not self._client_secret or not self._refresh_token:
            raise SolarEdgeAuthenticationError("SolarEdge authorization must be renewed.")
        if self._check_grant is not None:
            self._check_grant(self._config, reserve=True)
        # A timeout, cancellation or malformed response may have consumed the
        # one-use grant. Only a durably accepted successor can clear this latch.
        self._rotation_pending = True
        try:
            response = await self._http.post(
                f"{self.base_url}/oauth2/token",
                json={
                    "grant_type": "refresh_token",
                    "refresh_token": self._refresh_token,
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                },
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise SolarEdgeTransientError("Could not refresh SolarEdge authorization.") from exc
        access, refresh, expires_at = token_pair(response, self._clock.now())
        if refresh == self._refresh_token:
            raise SolarEdgeAuthenticationError("SolarEdge returned a previously used grant.")
        rotated = self._config.model_copy(update={
            "access_token": SecretStr(access), "refresh_token": SecretStr(refresh), "token_expires_at": expires_at,
        })
        if self._commit_rotation is not None:
            self._candidate_rotation = not self._commit_rotation(self._config, rotated)
        if self._token_update is not None:
            result = self._token_update(self._site_id, access, refresh, expires_at)
            if result is not None:
                await result
        self._config.access_token = rotated.access_token
        self._config.refresh_token = rotated.refresh_token
        self._config.token_expires_at = expires_at
        self._access_token, self._refresh_token, self._expires_at = access, refresh, expires_at
        self._rotation_pending = False

    async def close(self) -> None:
        if self._owns_http:
            await self._http.aclose()


# Kept as a source-compatible name for package internals; it is V2-only.
MonitoringApiClient = SolarEdgeV2Client


def token_pair(response: httpx.Response, now: dt.datetime) -> tuple[str, str, dt.datetime]:
    if not response.is_success:
        if response.is_error:
            _response_payload(response)
        raise SolarEdgeContractError("Unexpected SolarEdge token response.")

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate token field")
        return result

    try:
        payload = json.loads(response.content, object_pairs_hook=unique)
        access, refresh, seconds = payload["access_token"], payload["refresh_token"], payload["expires_in"]
        if not all(isinstance(value, str) and value and not any(c.isspace() for c in value) for value in (access, refresh)):
            raise ValueError
        if access == refresh or type(seconds) is not int or seconds <= 0:
            raise ValueError
        return access, refresh, now + dt.timedelta(seconds=seconds)
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        raise SolarEdgeContractError("Invalid SolarEdge token pair or expiry.") from None


def _response_payload(response: httpx.Response) -> dict[str, Any]:
    if response.status_code == 429:
        raise SolarEdgeRateLimitError(
            "SolarEdge V2 rate limit is exhausted.",
            retry_after_seconds=_retry_after(response.headers.get("Retry-After")),
        )
    if response.status_code == 401:
        raise SolarEdgeAuthenticationError("SolarEdge authorization is invalid or lacks the required scope.")
    if response.status_code == 403:
        raise SolarEdgePermissionError("SolarEdge authorization does not grant this site, scope, or endpoint.")
    if response.status_code >= 500:
        raise SolarEdgeTransientError(f"SolarEdge V2 returned HTTP {response.status_code}.")
    if response.status_code >= 400:
        raise SolarEdgeRequestError(f"SolarEdge V2 returned HTTP {response.status_code}.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise SolarEdgeContractError("SolarEdge V2 returned malformed JSON.") from exc
    if not isinstance(payload, dict):
        raise SolarEdgeContractError("SolarEdge V2 returned a non-object payload.")
    return payload


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(float(value), 0.0)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return max((parsed - dt.datetime.now(dt.timezone.utc)).total_seconds(), 0.0)
        except (TypeError, ValueError, OverflowError):
            return None


def _parse_devices(payload: dict[str, Any]) -> list[SolarEdgeDevice]:
    raw = payload.get("devices", [])
    if isinstance(raw, dict):
        raw = raw.get("items") or raw.get("device") or []
    if not isinstance(raw, list) or len(raw) > MAX_RECORDS:
        raise SolarEdgeContractError("SolarEdge device inventory exceeded the bounded contract.")
    result: list[SolarEdgeDevice] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        serial = str(item.get("serialNumber") or item.get("serial_number") or "").strip()
        kind = str(item.get("type") or item.get("deviceType") or "device").strip().lower()
        if serial:
            result.append(SolarEdgeDevice(serial, kind, _optional_text(item.get("model") or item.get("partNumber"))))
    return result


def _observation_time(value: Any) -> dt.datetime:
    try:
        if isinstance(value, str):
            parsed = dt.datetime.fromisoformat(value.strip())
            if parsed.tzinfo is not None:
                return parsed.astimezone(dt.timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise SolarEdgeContractError("SolarEdge power observation time is missing or invalid.")


def power_is_current(observed_at: str | None, now: dt.datetime) -> bool:
    try:
        return dt.timedelta(0) <= now - _observation_time(observed_at) <= MAX_POWER_AGE
    except SolarEdgeContractError:
        return False


def validate_power(reading: SolarEdgeReading, now: dt.datetime) -> None:
    power = (reading.production_power_w, reading.consumption_power_w, reading.grid_power_w, reading.battery_power_w)
    if not any(value is not None for value in power) or any(
        value is not None and _number(value) is None for value in (*power, reading.battery_soc_percent)
    ):
        raise SolarEdgeContractError("SolarEdge returned no usable power measurements.")
    if not power_is_current(reading.last_update, now):
        raise SolarEdgeContractError("SolarEdge power observation is outside the freshness window.")


def _timestamp(record: dict[str, Any], default: Any = None) -> Any:
    for key in ("timestamp", "date", "lastUpdateTime"):
        if key in record:
            return record[key]
    return default


def _power_metrics(payload: dict[str, Any], now: dt.datetime) -> tuple[dict[str, float], dt.datetime]:
    root = payload.get("power") if isinstance(payload.get("power"), dict) else payload
    samples: dict[str, tuple[dt.datetime, float]] = {}
    aliases = {
        "production": "production", "pv": "production", "consumption": "consumption", "load": "consumption",
        "import": "grid", "grid": "grid", "export": "grid", "storage": "storage", "battery": "storage",
        "stateofcharge": "storage_soc", "soc": "storage_soc",
    }
    series = root.get("meters") or root.get("values") or root.get("measurements") or []
    if isinstance(series, dict):
        series = [{"type": key, "values": value} for key, value in series.items()]
    if not isinstance(series, list):
        raise SolarEdgeContractError("SolarEdge power response has an invalid measurements collection.")
    for item in series:
        if not isinstance(item, dict):
            continue
        label = str(item.get("type") or item.get("name") or item.get("metric") or "").replace("_", "").lower()
        target = aliases.get(label)
        if not target:
            continue
        values = item.get("values", item.get("value"))
        for point in values if isinstance(values, list) else [values]:
            stamp = _timestamp(item, _timestamp(root))
            if isinstance(point, dict):
                stamp = _timestamp(point, stamp)
                point = point.get("value", point.get("total"))
            value = _number(point)
            if value is None:
                continue
            observed = _observation_time(stamp)
            if observed > now:
                raise SolarEdgeContractError("SolarEdge returned a future power observation.")
            if target in samples and samples[target][0] > observed:
                continue
            unit = str(item.get("unit") or root.get("unit") or "W").upper()
            factor = {"W": 1.0, "KW": 1000.0, "MW": 1_000_000.0, "%": 1.0}.get(unit)
            if factor is None:
                raise SolarEdgeContractError("SolarEdge power response used an unsupported unit.")
            signed = -abs(value) if label == "export" else value
            samples[target] = observed, signed * factor
    if not samples:
        raise SolarEdgeContractError("SolarEdge returned no usable power measurements.")
    # A single telemetry timestamp must not make the oldest included meter newer.
    return {key: sample[1] for key, sample in samples.items()}, min(sample[0] for sample in samples.values())


def _energy_total(value: Any) -> float | None:
    if not isinstance(value, dict):
        return None
    amount = _number(value.get("total"))
    if amount is None:
        return None
    unit = str(value.get("units") or value.get("unit") or "kWh").lower()
    return amount / 1000.0 if unit == "wh" else amount


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return float(value) if math.isfinite(value) else None
        except OverflowError:
            pass
    return None


def _optional_text(value: Any) -> str | None:
    return str(value) if value is not None else None
