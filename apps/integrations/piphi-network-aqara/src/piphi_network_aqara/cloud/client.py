from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from ..settings import reject_legacy_switches
from .models import (
    AqaraAuthTokens,
    AqaraCloudCredentials,
    AqaraCloudDevice,
    AqaraResourceInfo,
    AqaraResourceValue,
    AqaraScene,
    AqaraTraitInfo,
    AqaraTraitValue,
)


logger = logging.getLogger(__name__)

DEFAULT_API_DOMAINS = {
    "cn": "open-cn.aqara.com",
    "us": "open-usa.aqara.com",
    "eu": "open-ger.aqara.com",
    "kr": "open-kr.aqara.com",
    "ru": "open-ru.aqara.com",
    "sg": "open-sg.aqara.com",
}
DEFAULT_HTTP_TIMEOUT_SECONDS = 20.0
DEFAULT_RETRY_ATTEMPTS = 3
DEFAULT_RETRY_DELAY_SECONDS = 1.0
MAX_RETRY_DELAY_SECONDS = 30.0
MAX_PAGINATION_PAGES = 100


def _retry_after_seconds(value: str, now: float) -> float:
    value = value.strip()
    if not value:
        return 0.0
    if value.isascii() and value.isdecimal():
        return float(value)
    try:
        deadline = parsedate_to_datetime(value)
        if deadline.tzinfo is None:  # Obsolete asctime HTTP dates are UTC.
            deadline = deadline.replace(tzinfo=UTC)
        return max(0.0, deadline.timestamp() - now)
    except (ValueError, OverflowError, OSError):
        return 0.0


class AqaraCloudError(RuntimeError):
    """Base error for Aqara cloud operations."""


class AqaraCloudAuthError(AqaraCloudError):
    """Raised when Aqara cloud credentials are rejected."""


class AqaraCloudRateLimitError(AqaraCloudError):
    """Raised when Aqara cloud rate limits the client."""


class AqaraCloudRequestError(AqaraCloudError):
    """Raised for unexpected Aqara cloud request failures."""


class AqaraWriteUncertain(AqaraCloudRequestError):
    """A mutation may have taken effect. Do not retry it."""

    def __init__(self) -> None:
        super().__init__("Aqara write outcome uncertain; do not repeat the command.")


def _provider_error(code: int | str, payload: dict[str, Any]) -> AqaraCloudError:
    # Only fixed labels may reach diagnostics; provider text can echo request data.
    match str(code):
        case "401":
            return AqaraCloudAuthError("Aqara accessToken invalid (401).")
        case "403":
            return AqaraCloudAuthError("Aqara permission denied (403).")
        case "4001":
            return AqaraCloudAuthError("Aqara invalid_grant (4001).")
        case "5001":
            return AqaraCloudRequestError("Aqara resource missing (5001).")

    message = str(payload.get("message") or payload.get("msgDetails") or "").lower()
    if any(marker in message for marker in (
        "token", "auth", "permission", "invalid grant", "invalid_grant", "revoked", "expired credential",
    )):
        return AqaraCloudAuthError("Aqara authorization failed.")
    return AqaraCloudRequestError("Aqara request failed.")


class AqaraCloudClient:
    def __init__(
        self,
        *,
        timeout_seconds: float = DEFAULT_HTTP_TIMEOUT_SECONDS,
        retry_attempts: int = DEFAULT_RETRY_ATTEMPTS,
        retry_delay_seconds: float = DEFAULT_RETRY_DELAY_SECONDS,
        http_client: httpx.AsyncClient | None = None,
        test_api_base_url: str | None = None,
        nonce_factory: Callable[[int], str] = secrets.token_hex,
        wall_clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_pagination_pages: int = MAX_PAGINATION_PAGES,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.retry_attempts = max(int(retry_attempts), 1)
        self.retry_delay_seconds = max(0.0, float(retry_delay_seconds))
        self._http_client = http_client
        self._owns_http_client = http_client is None
        self._test_api_base_url = str(test_api_base_url or "").strip().rstrip("/") or None
        self._nonce_factory = nonce_factory
        self._wall_clock = wall_clock
        self._sleeper = sleeper
        self.max_pagination_pages = max(1, int(max_pagination_pages))
        if self._test_api_base_url and http_client is None:
            raise ValueError("test_api_base_url requires an injected test HTTP client.")
        self._resource_cache: dict[str, list[AqaraResourceInfo]] = {}
        self._trait_cache: dict[str, list[AqaraTraitInfo]] = {}

    async def aclose(self) -> None:
        if self._http_client is not None and self._owns_http_client:
            await self._http_client.aclose()
        self._http_client = None

    async def _client(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(timeout=self.timeout_seconds)
            self._owns_http_client = True
        return self._http_client

    def _base_url(self, credentials: AqaraCloudCredentials) -> str:
        if credentials.custom_api_domain:
            raise AqaraCloudRequestError("Custom Aqara API domains are not permitted.")
        if self._test_api_base_url:
            return self._test_api_base_url
        domain = DEFAULT_API_DOMAINS.get(str(credentials.region or "").strip().lower(), "")
        if not domain:
            raise AqaraCloudRequestError(
                f"Unsupported Aqara region. Use one of: {', '.join(sorted(DEFAULT_API_DOMAINS))}."
            )
        return f"https://{domain}"

    def _signed_headers(
        self,
        credentials: AqaraCloudCredentials,
        *,
        access_token: str | None,
    ) -> dict[str, str]:
        nonce = self._nonce_factory(8)
        request_time = str(int(self._wall_clock() * 1000))
        parts: list[tuple[str, str]] = []
        if access_token:
            parts.append(("Accesstoken", access_token))
        parts.extend(
            [
                ("Appid", credentials.app_id),
                ("Keyid", credentials.key_id),
                ("Nonce", nonce),
                ("Time", request_time),
            ]
        )
        sign_payload = "&".join(f"{key}={value}" for key, value in parts) + credentials.app_key
        sign = hashlib.md5(sign_payload.lower().encode("utf-8")).hexdigest()
        headers = {key: value for key, value in parts}
        headers["Sign"] = sign
        headers["Lang"] = credentials.lang or "en"
        headers["Content-Type"] = "application/json"
        return headers

    async def _request(
        self,
        credentials: AqaraCloudCredentials,
        *,
        payload: dict[str, Any],
        include_access_token: bool,
    ) -> dict[str, Any]:
        reject_legacy_switches()
        client = await self._client()
        url = f"{self._base_url(credentials)}/v3.0/open/api"
        # A lost response may already have consumed a credential or applied a mutation.
        attempts = self.retry_attempts if payload["intent"].startswith(("query.", "spec.query.")) else 1
        for attempt in range(1, attempts + 1):
            headers = self._signed_headers(
                credentials,
                access_token=credentials.access_token if include_access_token else None,
            )
            try:
                response = await client.post(url, headers=headers, json=payload)
            except httpx.RequestError as exc:
                response = None
                transport_error = type(exc).__name__

            if response is not None and response.status_code != 429 and response.status_code < 500:
                if response.status_code in {401, 403}:
                    raise AqaraCloudAuthError(
                        f"Aqara cloud request was rejected with status {response.status_code}."
                    )
                if response.status_code >= 400:
                    raise AqaraCloudRequestError(
                        f"Aqara cloud request failed with status {response.status_code}."
                    )
                payload_json = response.json()
                if not isinstance(payload_json, dict):
                    raise AqaraCloudRequestError("Aqara cloud returned a non-object response payload.")
                code = payload_json.get("code")
                if type(code) not in (int, str):
                    raise AqaraCloudRequestError("Aqara cloud returned an invalid result code.")
                if code not in (0, "0"):
                    raise _provider_error(code, payload_json)
                return payload_json

            # Await outside the handler so cancellation cannot chain a raw transport error.
            minimum = 0.0
            if response is None:
                if attempt >= attempts:
                    raise AqaraCloudRequestError(f"Aqara cloud request failed: {transport_error}")
            else:
                minimum = _retry_after_seconds(response.headers.get("Retry-After", ""), self._wall_clock())
                if attempt >= attempts or minimum > MAX_RETRY_DELAY_SECONDS:
                    if response.status_code == 429:
                        raise AqaraCloudRateLimitError("Aqara cloud API rate limit exceeded.")
                    break
            delay = min(self.retry_delay_seconds * attempt, MAX_RETRY_DELAY_SECONDS)
            await self._sleeper(max(delay, minimum))
        raise AqaraCloudRequestError(f"Aqara cloud request failed for payload intent={payload.get('intent')!r}")

    async def _request_intent(
        self,
        credentials: AqaraCloudCredentials,
        *,
        intent: str,
        data: Any,
        include_access_token: bool = True,
    ) -> Any:
        payload_json = await self._request(
            credentials,
            payload={"intent": intent, "data": data},
            include_access_token=include_access_token,
        )
        return payload_json.get("result")

    async def exchange_token(
        self,
        credentials: AqaraCloudCredentials,
        *,
        account: str,
        auth_code: str,
        account_type: int = 0,
    ) -> AqaraAuthTokens:
        result = await self._request_intent(
            credentials,
            intent="config.auth.getToken",
            data={
                "authCode": auth_code,
                "account": account,
                "accountType": int(account_type),
            },
            include_access_token=False,
        )
        if not isinstance(result, dict):
            raise AqaraCloudRequestError("Aqara token exchange returned an unexpected payload.")
        tokens = AqaraAuthTokens(
            access_token=str(result.get("accessToken") or "").strip(),
            refresh_token=str(result.get("refreshToken") or "").strip() or None,
            open_id=str(result.get("openId") or "").strip(),
            expires_in=_coerce_int(result.get("expiresIn")),
        )
        _validate_token_response(tokens, operation="exchange")
        return tokens

    async def refresh_access_token(self, credentials: AqaraCloudCredentials) -> AqaraAuthTokens:
        refresh_token = str(credentials.refresh_token or "").strip()
        if not refresh_token:
            raise AqaraCloudAuthError("Aqara refresh_token is required to refresh an expired access token.")
        result = await self._request_intent(
            credentials,
            intent="config.auth.refreshToken",
            data={"refreshToken": refresh_token},
            include_access_token=False,
        )
        if not isinstance(result, dict):
            raise AqaraCloudRequestError("Aqara token refresh returned an unexpected payload.")
        tokens = AqaraAuthTokens(
            access_token=str(result.get("accessToken") or "").strip(),
            refresh_token=str(result.get("refreshToken") or "").strip() or None,
            open_id=str(result.get("openId") or "").strip(),
            expires_in=_coerce_int(result.get("expiresIn")),
        )
        _validate_token_response(tokens, operation="refresh")
        return tokens

    async def list_devices(
        self,
        credentials: AqaraCloudCredentials,
        *,
        position_id: str = "",
        page_size: int = 100,
    ) -> list[AqaraCloudDevice]:
        devices: list[AqaraCloudDevice] = []
        seen_dids: set[str] = set()
        page_num = 1
        while page_num <= self.max_pagination_pages:
            result = await self._request_intent(
                credentials,
                intent="query.device.info",
                data={
                    "positionId": position_id,
                    "pageNum": page_num,
                    "pageSize": page_size,
                },
            )
            if not isinstance(result, dict):
                raise AqaraCloudRequestError("Aqara device discovery returned an unexpected payload.")
            raw_devices = result.get("data") if isinstance(result.get("data"), list) else []
            total_count = _coerce_int(result.get("totalCount"))
            for item in raw_devices:
                if not isinstance(item, dict):
                    continue
                did = str(item.get("did") or "").strip()
                if not did or did in seen_dids:
                    continue
                seen_dids.add(did)
                devices.append(
                    AqaraCloudDevice(
                        did=did,
                        name=str(item.get("deviceName") or did),
                        model=str(item.get("model") or "").strip(),
                        parent_did=str(item.get("parentDid") or "").strip() or None,
                        position_id=str(item.get("positionId") or "").strip() or None,
                        model_type=_coerce_int(item.get("modelType")),
                        state=_coerce_int(item.get("state")),
                        firmware_version=str(item.get("firmwareVersion") or "").strip() or None,
                        time_zone=str(item.get("timeZone") or "").strip() or None,
                        raw=dict(item),
                    )
                )
            if not raw_devices:
                break
            if total_count is not None:
                if len(devices) >= total_count:
                    break
            elif len(raw_devices) < page_size:
                break
            page_num += 1
        else:
            raise AqaraCloudRequestError(
                f"Aqara device pagination exceeded the {self.max_pagination_pages}-page safety bound."
            )
        logger.info(
            "Aqara devices listed region=%s discovered=%s",
            credentials.region,
            len(devices),
        )
        return devices

    async def resource_info(self, credentials: AqaraCloudCredentials, *, model: str) -> list[AqaraResourceInfo]:
        cache_key = f"{credentials.region}:{model}"
        cached = self._resource_cache.get(cache_key)
        if cached is not None:
            return cached
        result = await self._request_intent(
            credentials,
            intent="query.resource.info",
            data={"model": model},
        )
        if not isinstance(result, list):
            raise AqaraCloudRequestError("Aqara resource metadata returned an unexpected payload.")
        resources: list[AqaraResourceInfo] = []
        for item in result:
            if not isinstance(item, dict):
                continue
            resource_id = str(item.get("resourceId") or "").strip()
            if not resource_id:
                continue
            resources.append(
                AqaraResourceInfo(
                    resource_id=resource_id,
                    name=str(item.get("name") or resource_id).strip(),
                    description=str(item.get("description") or "").strip() or None,
                    access=_coerce_int(item.get("access")),
                    unit=_coerce_int(item.get("unit")),
                    enums=str(item.get("enums") or "").strip() or None,
                    default_value=str(item.get("defaultValue") or "").strip() or None,
                    min_value=_coerce_int(item.get("minValue")),
                    max_value=_coerce_int(item.get("maxValue")),
                    model=str(item.get("model") or model).strip(),
                    raw=dict(item),
                )
            )
        self._resource_cache[cache_key] = resources
        return resources

    def _source_timestamp_ms(self, value: Any) -> int | None:
        # Match runtime source-time validation before int() erases the wire format.
        if isinstance(value, str):
            text = value.strip()
            if len(text) > 13 or not text.isascii() or not text.isdecimal():
                return None
            value = int(text)
        if type(value) is not int or not 0 < value <= int(self._wall_clock() * 1000):
            return None
        return value

    async def resource_values(
        self,
        credentials: AqaraCloudCredentials,
        *,
        subject_id: str,
        resource_ids: list[str] | None = None,
    ) -> list[AqaraResourceValue]:
        resource_request: dict[str, Any] = {"subjectId": subject_id}
        if resource_ids:
            resource_request["resourceIds"] = resource_ids
        result = await self._request_intent(
            credentials,
            intent="query.resource.value",
            data={"resources": [resource_request]},
        )
        if not isinstance(result, list):
            raise AqaraCloudRequestError("Aqara resource value query returned an unexpected payload.")
        values: list[AqaraResourceValue] = []
        for item in result:
            if not isinstance(item, dict):
                continue
            if str(item.get("subjectId") or "").strip() != subject_id:
                continue
            resource_id = str(item.get("resourceId") or "").strip()
            if not resource_id:
                continue
            values.append(
                AqaraResourceValue(
                    subject_id=subject_id,
                    resource_id=resource_id,
                    value=str(item["value"]).strip() if item.get("value") is not None else "",
                    timestamp_ms=self._source_timestamp_ms(item.get("timeStamp")),
                )
            )
        return values

    @asynccontextmanager
    async def _write_once(self, credentials: AqaraCloudCredentials, *, intent: str, data: Any) -> AsyncIterator[int]:
        started = int(self._wall_clock() * 1000)
        try:
            await self._request_intent(credentials, intent=intent, data=data)
            yield started
        except AqaraWriteUncertain:
            raise
        except (AqaraCloudError, ValueError, TypeError, OverflowError):
            # Includes auth failures: never hand a mutation to the token-refresh retry path.
            raise AqaraWriteUncertain() from None

    def _confirm_write(
        self, started: int, rows: Any, target: dict[str, Any], requested: Any, *, timestamp: str,
    ) -> None:
        # Telemetry parsing tolerates padded identifiers and stringifies values.
        # Neither is evidence for a write: compare the original wire fields.
        if not isinstance(rows, list) or any(
            isinstance(value, str) and (not value or value != value.strip()) for value in target.values()
        ):
            raise AqaraWriteUncertain()
        matches = [
            row for row in rows if isinstance(row, dict) and all(
                type(row.get(key)) is type(value) and row[key] == value for key, value in target.items()
            )
        ]
        if len(matches) != 1:
            raise AqaraWriteUncertain()
        observed = matches[0].get("value")
        recorded = matches[0].get(timestamp)
        # Resource integers can arrive as JSON integers or decimal text.
        # Trait values retain their declared wire type (including booleans).
        if "resourceId" in target and type(observed) is int:
            observed = str(observed)
        if (
            type(recorded) is not int
            or not started <= recorded <= int(self._wall_clock() * 1000)
            or type(requested) not in (str, int, float, bool)
            or (isinstance(requested, str) and (not requested or requested != requested.strip()))
            or (isinstance(requested, float) and not math.isfinite(requested))
            or type(observed) is not type(requested)
            or observed != requested
        ):
            raise AqaraWriteUncertain()

    async def write_resource(
        self,
        credentials: AqaraCloudCredentials,
        *,
        subject_id: str,
        resource_id: str,
        value: str,
    ) -> None:
        async with self._write_once(
            credentials,
            intent="write.resource.device",
            data=[
                {
                    "subjectId": subject_id,
                    "resources": [
                        {
                            "resourceId": resource_id,
                            "value": value,
                        }
                    ],
                }
            ],
        ) as started:
            rows = await self._request_intent(
                credentials, intent="query.resource.value",
                data={"resources": [{"subjectId": subject_id, "resourceIds": [resource_id]}]},
            )
            self._confirm_write(
                started, rows, {"subjectId": subject_id, "resourceId": resource_id}, value, timestamp="timeStamp",
            )

    async def trait_info(
        self,
        credentials: AqaraCloudCredentials,
        *,
        model: str,
        device_id: str,
    ) -> list[AqaraTraitInfo]:
        cache_key = f"{credentials.region}:{model}:{device_id if str(model).lower().startswith('aqara.matter') else ''}"
        cached = self._trait_cache.get(cache_key)
        if cached is not None:
            return cached
        if str(model).lower().startswith("aqara.matter"):
            result = await self._request_intent(
                credentials,
                intent="spec.query.specdevice.config",
                data={"dids": [device_id]},
            )
            data = result.get("data") if isinstance(result, dict) else None
            configs = data if isinstance(data, list) else []
        else:
            result = await self._request_intent(
                credentials,
                intent="spec.query.qlinkmodel.config",
                data={"models": [model]},
            )
            data = result.get("data") if isinstance(result, dict) else None
            config = data.get(model) if isinstance(data, dict) else None
            configs = [config] if isinstance(config, dict) else []

        traits: list[AqaraTraitInfo] = []
        for config in configs:
            for endpoint in config.get("endpoints") if isinstance(config.get("endpoints"), list) else []:
                if not isinstance(endpoint, dict):
                    continue
                endpoint_id = _coerce_int(endpoint.get("endpointId"))
                if endpoint_id is None:
                    continue
                for function in endpoint.get("functions") if isinstance(endpoint.get("functions"), list) else []:
                    if not isinstance(function, dict):
                        continue
                    function_code = str(function.get("functionCode") or "").strip()
                    for item in function.get("traits") if isinstance(function.get("traits"), list) else []:
                        if not isinstance(item, dict):
                            continue
                        trait_code = str(item.get("traitCode") or "").strip()
                        parameter = item.get("parameter") or item.get("attribute")
                        if not trait_code or not isinstance(parameter, dict):
                            continue
                        raw_values = parameter.get("supportedValues") or parameter.get("enums")
                        supported_values: dict[str, str] = {}
                        if isinstance(raw_values, list):
                            for enum_item in raw_values:
                                if not isinstance(enum_item, dict):
                                    continue
                                key = str(enum_item.get("key") or "").strip()
                                raw_value = enum_item.get("value")
                                value = str(raw_value).strip() if raw_value is not None else ""
                                if key and value and key not in supported_values:
                                    supported_values[key] = value
                        traits.append(
                            AqaraTraitInfo(
                                endpoint_id=endpoint_id,
                                function_code=function_code,
                                trait_code=trait_code,
                                readable=bool(parameter.get("readable")),
                                writable=bool(parameter.get("writable")),
                                subscribable=bool(parameter.get("subscribable") or parameter.get("reportable")),
                                value_type=str(parameter.get("type") or parameter.get("format") or "").strip() or None,
                                unit=str(parameter.get("unit") or "").strip() or None,
                                min_value=_coerce_number(parameter.get("min")),
                                max_value=_coerce_number(parameter.get("max")),
                                step=_coerce_number(parameter.get("step")),
                                default_value=parameter.get("defaultValue"),
                                supported_values=supported_values,
                            )
                        )
        self._trait_cache[cache_key] = traits
        return traits

    async def trait_values(
        self,
        credentials: AqaraCloudCredentials,
        *,
        device_id: str,
        traits: list[AqaraTraitInfo],
    ) -> list[AqaraTraitValue]:
        readable = [trait for trait in traits if trait.readable][:50]
        if not readable:
            return []
        result = await self._request_intent(
            credentials,
            intent="spec.query.trait",
            data={
                "traits": [
                    {
                        "deviceId": device_id,
                        "endpointId": trait.endpoint_id,
                        "functionCode": trait.function_code,
                        "traitCode": trait.trait_code,
                    }
                    for trait in readable
                ]
            },
        )
        data = result.get("data") if isinstance(result, dict) else None
        values: list[AqaraTraitValue] = []
        for item in data if isinstance(data, list) else []:
            if not isinstance(item, dict) or str(item.get("deviceId") or "").strip() != device_id:
                continue
            endpoint = _coerce_int(item.get("endpointId"))
            if endpoint is None:
                continue
            values.append(
                AqaraTraitValue(
                    endpoint_id=endpoint,
                    function_code=str(item.get("functionCode") or "").strip(),
                    trait_code=str(item.get("traitCode") or "").strip(),
                    value=item.get("value"),
                    timestamp_ms=self._source_timestamp_ms(item.get("time")),
                )
            )
        return values

    async def write_trait(
        self,
        credentials: AqaraCloudCredentials,
        *,
        device_id: str,
        endpoint_id: int,
        function_code: str,
        trait_code: str,
        value: Any,
    ) -> None:
        target = {
            "deviceId": device_id, "endpointId": endpoint_id,
            "functionCode": function_code, "traitCode": trait_code,
        }
        async with self._write_once(
            credentials,
            intent="spec.write.trait",
            data={"traits": [{**target, "value": value}]},
        ) as started:
            result = await self._request_intent(credentials, intent="spec.query.trait", data={"traits": [target]})
            rows = result.get("data") if isinstance(result, dict) else None
            self._confirm_write(started, rows, target, value, timestamp="time")

    async def subscribe_traits(
        self,
        credentials: AqaraCloudCredentials,
        *,
        traits: list[dict[str, Any]],
    ) -> None:
        await self._request_intent(
            credentials,
            intent="spec.config.trait.subscribe",
            data={"traits": traits},
        )

    async def unsubscribe_traits(
        self,
        credentials: AqaraCloudCredentials,
        *,
        traits: list[dict[str, Any]],
    ) -> None:
        await self._request_intent(
            credentials,
            intent="spec.config.trait.unsubscribe",
            data={"traits": traits},
        )

    async def list_scenes(
        self,
        credentials: AqaraCloudCredentials,
        *,
        subject_id: str,
    ) -> list[AqaraScene]:
        result = await self._request_intent(
            credentials,
            intent="query.scene.listBySubjectId",
            data={"subjectId": subject_id},
        )
        raw_items = result.get("data") if isinstance(result, dict) else result
        scenes: list[AqaraScene] = []
        seen_ids: set[str] = set()
        for item in raw_items if isinstance(raw_items, list) else []:
            if not isinstance(item, dict):
                continue
            scene_id = str(item.get("sceneId") or "").strip()
            name = str(item.get("name") or "").strip()
            if not scene_id or not name or scene_id in seen_ids:
                continue
            seen_ids.add(scene_id)
            scenes.append(
                AqaraScene(
                    scene_id=scene_id,
                    name=name,
                    model=str(item.get("model") or "").strip() or None,
                    localize=_coerce_int(item.get("localize") if item.get("localize") is not None else item.get("localizd")),
                )
            )
        return scenes

    async def run_scene(
        self,
        credentials: AqaraCloudCredentials,
        *,
        scene_id: str,
    ) -> None:
        async with self._write_once(
            credentials,
            intent="config.scene.run",
            data={"sceneId": scene_id},
        ):
            # Scene acknowledgements carry no observable target state.
            raise AqaraWriteUncertain()

    async def subscribe_resources(
        self,
        credentials: AqaraCloudCredentials,
        *,
        resources: list[dict[str, Any]],
    ) -> None:
        await self._request_intent(
            credentials,
            intent="config.resource.subscribe",
            data={"resources": resources},
        )

    async def unsubscribe_resources(
        self,
        credentials: AqaraCloudCredentials,
        *,
        resources: list[dict[str, Any]],
    ) -> None:
        await self._request_intent(
            credentials,
            intent="config.resource.unsubscribe",
            data={"resources": resources},
        )


def _coerce_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _coerce_number(value: Any) -> int | float | None:
    if value is None:
        return None
    try:
        numeric = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return int(numeric) if numeric.is_integer() else numeric


def _validate_token_response(tokens: AqaraAuthTokens, *, operation: str) -> None:
    if not tokens.access_token or not tokens.open_id:
        raise AqaraCloudAuthError(
            f"Aqara token {operation} did not return a usable access token and account identity. Reauthenticate the account."
        )
