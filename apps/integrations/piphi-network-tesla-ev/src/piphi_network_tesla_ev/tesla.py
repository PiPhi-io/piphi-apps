from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from collections.abc import Callable, Iterator
from typing import Any

import httpx
from pydantic import SecretStr


FLEET_API_BASE_URLS = {
    "na": "https://fleet-api.prd.na.vn.cloud.tesla.com",
    "eu": "https://fleet-api.prd.eu.vn.cloud.tesla.com",
    "cn": "https://fleet-api.prd.cn.vn.cloud.tesla.cn",
}
MAX_RETRY_AFTER_SECONDS = 3600
# PiPhi's sensor.online freshness policy in src/behaviors.json.
MAX_SAMPLE_AGE_MS = 600_000


class TeslaAPIError(RuntimeError):
    """A categorized Fleet API failure safe to expose without vendor payloads."""

    def __init__(
        self,
        category: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
        retry_after_seconds: int | None = None,
    ) -> None:
        super().__init__(f"Tesla Fleet API request failed ({category})")
        self.category = category
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds


def _number(value: Any) -> int | float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _string(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _boolean(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _first_number(*values: Any) -> int | float | None:
    return next((_number(value) for value in values if _number(value) is not None), None)


def resolve_fleet_api_base_url(region: str = "na", override: str | None = None) -> str:
    if region not in FLEET_API_BASE_URLS:
        raise ValueError(f"Unsupported Tesla Fleet API region: {region}")
    expected = FLEET_API_BASE_URLS[region]
    if override is not None and override.rstrip("/") != expected:
        raise ValueError("Fleet API endpoint overrides are not permitted")
    return expected


def _retry_after(response: httpx.Response, now: Callable[[], datetime]) -> int | None:
    value = response.headers.get("retry-after")
    if not value:
        return None
    try:
        return min(MAX_RETRY_AFTER_SECONDS, max(0, int(value)))
    except ValueError:
        try:
            return min(
                MAX_RETRY_AFTER_SECONDS,
                max(0, int((parsedate_to_datetime(value) - now()).total_seconds())),
            )
        except (TypeError, ValueError, OverflowError):
            return None


def _classify_failure(status: int, payload: dict[str, Any]) -> str:
    detail = str(payload.get("error_description") or payload.get("error") or "").lower()
    if status == 401:
        return "authentication_required"
    if status == 403:
        return "scope_or_consent_denied"
    if status == 408:
        return "request_timeout"
    if status == 421:
        return "wrong_region"
    if status == 429:
        return "rate_limited"
    if status == 404:
        return "not_found"
    if status == 412:
        return "precondition_failed"
    if "billing" in detail or "payment" in detail:
        return "billing_suspended"
    if status >= 500:
        return "vendor_unavailable"
    return "request_rejected"


@dataclass(slots=True)
class TeslaClient:
    access_token: SecretStr | str
    region: str = "na"
    timeout: float = 15.0
    transport: httpx.AsyncBaseTransport | None = None
    now: Callable[[], datetime] = lambda: datetime.now(UTC)

    async def _request_envelope(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        token = self.access_token.get_secret_value() if isinstance(self.access_token, SecretStr) else self.access_token
        url = f"{resolve_fleet_api_base_url(self.region)}{path}"
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                response = await client.request(
                    method,
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                )
        except httpx.TimeoutException as exc:
            raise TeslaAPIError("request_timeout", retryable=True) from exc
        except httpx.TransportError as exc:
            raise TeslaAPIError("transport_unavailable", retryable=True) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        body = payload if isinstance(payload, dict) else {}
        if response.status_code >= 400 or body.get("error") or body.get("error_description"):
            category = _classify_failure(response.status_code, body)
            raise TeslaAPIError(
                category,
                status_code=response.status_code,
                retryable=response.status_code in {408, 429} or response.status_code >= 500,
                retry_after_seconds=_retry_after(response, self.now),
            )
        if "response" not in body:
            raise TeslaAPIError("invalid_response")
        return body

    async def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
    ) -> Any:
        return (await self._request_envelope(path, method=method, params=params))["response"]

    async def list_vehicles(self) -> list[dict[str, Any]]:
        vehicles: list[dict[str, Any]] = []
        page = 1
        while page <= 100:
            envelope = await self._request_envelope(
                "/api/1/vehicles", params={"page": page, "per_page": 100}
            )
            response = envelope["response"]
            if not isinstance(response, list):
                raise TeslaAPIError("invalid_response")
            vehicles.extend(
                normalize_summary(item, fallback_vin="")
                for item in response
                if isinstance(item, dict)
            )
            pagination = envelope.get("pagination")
            if not isinstance(pagination, dict) or pagination.get("next") in (None, "", False):
                break
            next_page = pagination.get("next")
            page = int(next_page) if isinstance(next_page, (int, str)) and str(next_page).isdigit() else page + 1
        else:
            raise TeslaAPIError("pagination_limit_exceeded")
        return vehicles

    async def vehicle_summary(self, vin: str, *, require_returned_vin: bool = False) -> dict[str, Any]:
        response = _object(await self._request(f"/api/1/vehicles/{vin}"))
        return normalize_summary(response, fallback_vin="" if require_returned_vin else vin)

    async def vehicle_data(self, vin: str, *, include_location: bool = False) -> dict[str, Any]:
        endpoints = ["charge_state", "climate_state", "vehicle_state"]
        if include_location:
            endpoints.extend(["drive_state", "location_data"])
        return _object(
            await self._request(
                f"/api/1/vehicles/{vin}/vehicle_data",
                params={"endpoints": ";".join(endpoints)},
            )
        )

    async def vehicle_data_cached(self, vin: str) -> dict[str, Any]:
        return _object(await self._request(f"/api/1/vehicles/{vin}/vehicle_data_cached"))

    async def wake(self, vin: str) -> dict[str, Any]:
        return normalize_summary(_object(await self._request(f"/api/1/vehicles/{vin}/wake_up", method="POST")), fallback_vin=vin)


def normalize_summary(value: dict[str, Any], *, fallback_vin: str) -> dict[str, Any]:
    identifier = value.get("id")
    granular_access = _object(value.get("granular_access"))
    return {
        "id": identifier if isinstance(identifier, (int, str)) else None,
        "id_s": _string(value.get("id_s")),
        "vehicle_id": _number(value.get("vehicle_id")),
        "vin": str(value.get("vin") or fallback_vin),
        "display_name": _string(value.get("display_name")),
        "state": _string(value.get("state")),
        "timestamp": value.get("timestamp"),
        "in_service": _boolean(value.get("in_service")),
        "hide_private": granular_access.get("hide_private") is True,
    }


CHARGE_FIELDS = (
    "batteryLevel", "usableBatteryLevel", "chargingState", "chargeLimitSoc",
    "timeToFullChargeHours", "chargerPowerKw", "batteryRangeMiles", "chargeCurrentAmps",
    "chargeEnergyAddedKwh", "pluggedIn",
)
CLIMATE_FIELDS = ("insideTempC", "outsideTempC", "climateOn")
VEHICLE_FIELDS = ("isLocked", "odometerMiles")
LOCATION_FIELDS = ("speedMph", "latitude", "longitude", "headingDegrees")
DRIVE_FIELDS = (*LOCATION_FIELDS, "shiftState")
DETAIL_FIELDS = (*CHARGE_FIELDS, *CLIMATE_FIELDS, *VEHICLE_FIELDS, *DRIVE_FIELDS)


def _sample_ms(block: dict[str, Any], checked: datetime) -> int | None:
    # Fleet timestamps are integer epoch milliseconds, not seconds or poll times.
    value = block.get("timestamp")
    if type(value) is int and 1_000_000_000_000 <= value <= int(checked.timestamp() * 1000):
        return value
    return None


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat().replace("+00:00", "Z")


def _current(ms: int | None, checked: datetime) -> bool:
    return ms is not None and 0 <= int(checked.timestamp() * 1000) - ms <= MAX_SAMPLE_AGE_MS


def current_online(state: dict[str, Any], checked: datetime) -> bool:
    """A displayed or retained online value alone cannot authorize a live read."""
    return (
        state["online"] is True
        and "online" not in state["retainedFields"]
        and _current(state["sampleTimes"].get("online"), checked)
    )


def normalize_summary_state(
    config: dict[str, Any],
    summary: dict[str, Any],
    previous: dict[str, Any] | None = None,
    *,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    checked = now()
    reported = _string(summary.get("state"))
    vehicle_state = reported or "unknown"
    prior = previous or {}
    prior_times = prior.get("sampleTimes", {})
    summary_ms = _sample_ms(summary, checked) if reported else None
    previous_ms = prior_times.get("vehicleState")
    keep_summary = previous_ms is not None and (summary_ms is None or summary_ms <= previous_ms)
    allowed = (
        config.get("include_location") is True and summary.get("hide_private") is not True
        and not keep_summary and _current(summary_ms, checked)
    )
    visible = [key for key in DETAIL_FIELDS if allowed or key not in LOCATION_FIELDS]
    retained = [key for key in visible if prior.get(key) is not None]
    times = {key: ms for key, ms in prior_times.items() if key in retained}
    last_detail = max(times.values(), default=None)
    # Connectivity is one observation. Its watermark must survive detail-only
    # reads and restarts, independent of the newest battery or climate sample.
    if keep_summary:
        vehicle_state = prior["vehicleState"]
        retained.extend(("vehicleState", "online", "reachable"))
        times["vehicleState"] = previous_ms
        if "online" in prior_times:
            times["online"] = prior_times["online"]
    elif summary_ms is not None:
        times["vehicleState"] = summary_ms
        if vehicle_state in {"online", "offline", "asleep", "disconnected"}:
            times["online"] = summary_ms
    state = {
        "deviceId": str(config["device_id"]),
        "configId": str(config["configId"]),
        "displayName": str(config.get("vehicle_name") or summary.get("display_name") or "Tesla vehicle").strip(),
        "region": str(config.get("region") or "na"),
        "online": vehicle_state == "online",
        "reachable": vehicle_state in {"online", "asleep"},
        "vehicleState": vehicle_state,
        "inService": bool(prior.get("inService") if keep_summary else summary.get("in_service")),
        "includeLocation": allowed,
        "sampleTimes": times,
        "retainedFields": retained,
        "lastRefreshAt": _iso(last_detail) if last_detail is not None else None,
        "observedAt": None,
        "lastCheckedAt": checked.isoformat().replace("+00:00", "Z"),
        "lastCommandAt": prior.get("lastCommandAt"),
        "errorCategory": None,
        "dataQuality": "last_known" if retained else "summary_only",
        "stale": True,
        "source": "summary",
    }
    for field in DETAIL_FIELDS:
        state[field] = prior.get(field) if field in retained else None
    return state


def _plugged_in(charge_state: dict[str, Any], charging_state: str | None) -> bool | None:
    cable = _string(charge_state.get("conn_charge_cable")) or _string(charge_state.get("charging_cable_type"))
    if cable:
        normalized = cable.lower()
        return False if normalized in {"<invalid>", "invalid", "none"} or ("no" in normalized and "cable" in normalized) else True
    if charge_state.get("charge_port_door_open") is True:
        return True
    if charging_state:
        if charging_state.lower() == "disconnected":
            return False
        if charging_state.lower() in {"charging", "complete", "starting", "stopped", "pending", "nopower"}:
            return True
    return None


def normalize_vehicle_data_state(
    config: dict[str, Any],
    summary: dict[str, Any],
    vehicle_data: dict[str, Any],
    previous: dict[str, Any] | None = None,
    *,
    source: str = "vehicle_data",
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    summary_checked_at: datetime | None = None,
) -> dict[str, Any]:
    checked = now()
    # A future-dated summary must not become valid while awaiting the detail response.
    state = normalize_summary_state(config, summary, previous, now=lambda: summary_checked_at or checked)
    charge = _object(vehicle_data.get("charge_state")); climate = _object(vehicle_data.get("climate_state"))
    drive = _object(vehicle_data.get("drive_state")); vehicle = _object(vehicle_data.get("vehicle_state"))
    charging_state = _string(charge.get("charging_state")); include_location = state["includeLocation"]
    values = {
        "batteryLevel": _number(charge.get("battery_level")), "usableBatteryLevel": _number(charge.get("usable_battery_level")),
        "chargingState": charging_state, "chargeLimitSoc": _number(charge.get("charge_limit_soc")),
        "timeToFullChargeHours": _number(charge.get("time_to_full_charge")), "chargerPowerKw": _number(charge.get("charger_power")),
        "batteryRangeMiles": _first_number(charge.get("battery_range"), charge.get("est_battery_range"), charge.get("ideal_battery_range")),
        "chargeCurrentAmps": _first_number(charge.get("charger_actual_current"), charge.get("charge_current_request"), charge.get("charge_current_request_max")),
        "chargeEnergyAddedKwh": _number(charge.get("charge_energy_added")), "pluggedIn": _plugged_in(charge, charging_state),
        "insideTempC": _number(climate.get("inside_temp")), "outsideTempC": _number(climate.get("outside_temp")),
        "climateOn": _boolean(climate.get("is_climate_on")), "isLocked": _boolean(vehicle.get("locked")),
        "odometerMiles": _number(vehicle.get("odometer")), "speedMph": _number(drive.get("speed")) if include_location else None,
        "latitude": _number(drive.get("latitude")) if include_location else None, "longitude": _number(drive.get("longitude")) if include_location else None,
        "headingDegrees": _number(drive.get("heading")) if include_location else None, "shiftState": _string(drive.get("shift_state")),
    }
    # Only the summary describes present connectivity. A cached detail response
    # can contain an old "online" state and independently dated measurements.
    times = state["sampleTimes"]
    retained = state["retainedFields"]
    observed = []
    unverified = []
    for block, fields in ((charge, CHARGE_FIELDS), (climate, CLIMATE_FIELDS),
                          (vehicle, VEHICLE_FIELDS), (drive, DRIVE_FIELDS)):
        ms = _sample_ms(block, checked)
        for field in fields:
            if values[field] is None:
                continue
            if ms is None:
                if field not in retained:
                    state[field] = values[field]
                    unverified.append(field)
                continue
            if field in times and ms <= times[field]:
                continue
            if field in retained:
                retained.remove(field)
            state[field] = values[field]
            times[field] = ms
            observed.append(ms)
    state["source"] = source
    state["unverifiedFields"] = unverified
    if observed:
        state["observedAt"] = _iso(max(observed))
        latest = max(times[key] for key in DETAIL_FIELDS if key in times)
        state["lastRefreshAt"] = _iso(latest)
        if latest in observed:
            times["lastRefreshAt"] = latest
        if source == "vehicle_data_cached":
            state["dataQuality"] = "cached"
        elif not _current(max(observed), checked):
            state["dataQuality"] = "archival"
        elif retained or unverified or not current_online(state, checked) or not _current(min(observed), checked):
            state["dataQuality"] = "partial"
        else:
            state.update(dataQuality="fresh", stale=False)
    elif unverified and not retained:
        state["dataQuality"] = "unverified"
    return state


def telemetry_batches(state: dict[str, Any]) -> Iterator[tuple[str, dict[str, Any], dict[str, str]]]:
    """Group only measurements observed in this read by their Fleet sample time."""
    if state.get("errorCategory"):
        return
    mapping = {
        "online": "online", "battery_level": "batteryLevel", "usable_battery_level": "usableBatteryLevel",
        "charging_state": "chargingState", "charge_limit_soc": "chargeLimitSoc", "time_to_full_charge_hours": "timeToFullChargeHours",
        "charger_power_kw": "chargerPowerKw", "battery_range_miles": "batteryRangeMiles", "charge_current_amps": "chargeCurrentAmps",
        "charge_energy_added_kwh": "chargeEnergyAddedKwh", "plugged_in": "pluggedIn", "inside_temp_c": "insideTempC",
        "outside_temp_c": "outsideTempC", "climate_on": "climateOn", "is_locked": "isLocked", "odometer_miles": "odometerMiles",
        "vehicle_state": "vehicleState", "shift_state": "shiftState", "last_refresh_at": "lastRefreshAt",
    }
    if state.get("includeLocation"):
        mapping.update({"speed_mph": "speedMph", "heading_degrees": "headingDegrees", "latitude": "latitude", "longitude": "longitude"})
    units = {"battery_level": "%", "usable_battery_level": "%", "charge_limit_soc": "%", "time_to_full_charge_hours": "h", "charger_power_kw": "kW", "battery_range_miles": "mi", "charge_current_amps": "A", "charge_energy_added_kwh": "kWh", "inside_temp_c": "C", "outside_temp_c": "C", "odometer_miles": "mi"}
    if state.get("includeLocation"):
        units.update({"speed_mph": "mph", "heading_degrees": "degrees", "latitude": "degrees", "longitude": "degrees"})
    groups: dict[int, dict[str, Any]] = {}
    for metric, field in mapping.items():
        ms = state.get("sampleTimes", {}).get(field)
        if ms is not None and field not in state.get("retainedFields", ()):
            groups.setdefault(ms, {})[metric] = state[field]
    for ms, metrics in sorted(groups.items()):
        yield _iso(ms), metrics, {key: units[key] for key in metrics if key in units}
