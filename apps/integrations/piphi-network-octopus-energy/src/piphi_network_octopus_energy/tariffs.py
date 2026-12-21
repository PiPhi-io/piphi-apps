"""Strict client for Octopus's public electricity standard-unit-rates API."""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from .settings import reject_legacy_provider

API_ORIGIN = "https://api.octopus.energy"
CODE = re.compile(r"[A-Z0-9-]{3,80}\Z")
SINGLE_REGISTER_TARIFF = re.compile(r"E-1R-(?P<product>[A-Z0-9-]+)-(?P<region>[A-P])\Z")
MAX_PAGES = 3
MAX_RETRIES = 3
MAX_RETRY_DELAY_SECONDS = 2.0
PAGE_SIZE = 100
Sleep = Callable[[float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class TariffRates:
    current_p_kwh: float
    next_p_kwh: float | None
    current_valid_to: str
    current_valid_from: str
    next_valid_from: str | None = None
    next_valid_to: str | None = None
    fetched_at: str | None = None


def normalize_codes(product_code: str, tariff_code: str) -> tuple[str, str, str]:
    """Validate the deliberately narrow GB electricity single-register scope."""
    product = product_code.strip().upper()
    tariff = tariff_code.strip().upper()
    if not CODE.fullmatch(product) or not CODE.fullmatch(tariff):
        raise ValueError("Invalid Octopus product or tariff code")
    match = SINGLE_REGISTER_TARIFF.fullmatch(tariff)
    if match is None or match.group("product") != product:
        raise ValueError(
            "Only matching GB single-register electricity tariff codes (E-1R-<product>-<region>) are supported"
        )
    return product, tariff, match.group("region")


def _instant(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else None


def parse_rates(payload: Any, *, now: datetime) -> TariffRates:
    """Validate intervals and select current/next without inventing missing prices."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    instant = now.astimezone(UTC)
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise TypeError("Octopus rates response has no results")

    # The API can repeat an interval by payment method. Collapse exact records,
    # prefer DIRECT_DEBIT over the generic row, and reject contradictory records.
    intervals: dict[tuple[datetime, datetime], dict[str | None, float]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Malformed Octopus tariff row")
        start = _instant(row.get("valid_from"))
        end = _instant(row.get("valid_to"))
        method = row.get("payment_method")
        try:
            price = float(row.get("value_inc_vat"))
        except (TypeError, ValueError) as exc:
            raise ValueError("Malformed Octopus tariff price") from exc
        if start is None or end is None or end <= start or not math.isfinite(price):
            raise ValueError("Malformed Octopus tariff interval")
        if method not in (None, "DIRECT_DEBIT"):
            continue
        methods = intervals.setdefault((start, end), {})
        if method in methods and methods[method] != price:
            raise ValueError("Conflicting duplicate Octopus tariff interval")
        methods[method] = price

    normalized = sorted(
        (start, end, methods.get("DIRECT_DEBIT", methods.get(None)))
        for (start, end), methods in intervals.items()
    )
    normalized = [(start, end, price) for start, end, price in normalized if price is not None]
    for previous, following in zip(normalized, normalized[1:]):
        if following[0] < previous[1]:
            raise ValueError("Overlapping Octopus tariff intervals")

    active = [row for row in normalized if row[0] <= instant < row[1]]
    if len(active) != 1:
        raise ValueError("No unambiguous current tariff rate was returned")
    current = active[0]
    upcoming = [row for row in normalized if row[0] >= current[1]]
    next_rate = upcoming[0] if upcoming else None
    if next_rate is not None and next_rate[0] != current[1]:
        raise ValueError("Gap between current and next Octopus tariff intervals")
    return TariffRates(
        current_p_kwh=current[2],
        next_p_kwh=next_rate[2] if next_rate else None,
        current_valid_from=current[0].isoformat(),
        current_valid_to=current[1].isoformat(),
        next_valid_from=next_rate[0].isoformat() if next_rate else None,
        next_valid_to=next_rate[1].isoformat() if next_rate else None,
        fetched_at=instant.isoformat(),
    )


def _retry_delay(response: httpx.Response, attempt: int, *, now: datetime) -> float:
    retry_after = response.headers.get("retry-after")
    if retry_after is not None:
        try:
            delay = float(retry_after)
        except ValueError:
            try:
                parsed = parsedate_to_datetime(retry_after).astimezone(UTC)
                delay = (parsed - now.astimezone(UTC)).total_seconds()
            except (TypeError, ValueError, OverflowError):
                delay = -1
        if delay >= 0:
            return min(MAX_RETRY_DELAY_SECONDS, delay)
    return min(MAX_RETRY_DELAY_SECONDS, 0.1 * (2**attempt))


async def _get_with_retries(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, object] | None = None,
    now: datetime,
    sleep: Sleep = asyncio.sleep,
) -> httpx.Response:
    for attempt in range(MAX_RETRIES):
        reject_legacy_provider()
        try:
            response = await client.get(url, params=params)
        except (httpx.TimeoutException, httpx.NetworkError):
            if attempt + 1 == MAX_RETRIES:
                raise
            await sleep(min(MAX_RETRY_DELAY_SECONDS, 0.1 * (2**attempt)))
            continue
        if response.status_code != 429 and response.status_code < 500:
            return response
        if attempt + 1 == MAX_RETRIES:
            return response
        await sleep(_retry_delay(response, attempt, now=now))
    raise AssertionError("unreachable")


async def fetch_rates(
    product_code: str,
    tariff_code: str,
    *,
    now: datetime | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    sleep: Sleep = asyncio.sleep,
) -> TariffRates:
    reject_legacy_provider()
    product, tariff, _region = normalize_codes(product_code, tariff_code)
    instant = now or datetime.now(UTC)
    if instant.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    instant = instant.astimezone(UTC)
    start = instant - timedelta(hours=1)
    end = instant + timedelta(hours=25)
    url = f"{API_ORIGIN}/v1/products/{product}/electricity-tariffs/{tariff}/standard-unit-rates/"
    async with httpx.AsyncClient(timeout=httpx.Timeout(8.0, connect=5.0), transport=transport) as client:
        params = {"period_from": start.isoformat(), "period_to": end.isoformat(), "page_size": PAGE_SIZE}
        results: list[Any] = []
        next_url: str | None = url
        seen: set[str] = set()
        for page_number in range(MAX_PAGES):
            if next_url in seen:
                raise ValueError("Octopus pagination loop detected")
            seen.add(next_url)
            response = await _get_with_retries(
                client,
                next_url,
                params=params if page_number == 0 else None,
                now=instant,
                sleep=sleep,
            )
            response.raise_for_status()
            try:
                payload = response.json()
            except ValueError as exc:
                raise ValueError("Octopus rates response is not JSON") from exc
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                raise TypeError("Octopus rates response has no results")
            results.extend(payload["results"])
            candidate = payload.get("next")
            if candidate is None:
                next_url = None
                break
            if not isinstance(candidate, str):
                raise ValueError("Invalid Octopus pagination link")
            parsed_next = httpx.URL(candidate)
            if (
                parsed_next.scheme != "https"
                or parsed_next.host != "api.octopus.energy"
                or parsed_next.path != httpx.URL(url).path
                or parsed_next.params.get("period_from") != start.isoformat()
                or parsed_next.params.get("period_to") != end.isoformat()
                or parsed_next.params.get("page_size") != str(PAGE_SIZE)
            ):
                raise ValueError("Unsafe Octopus pagination link")
            next_url = candidate
        if next_url is not None:
            raise ValueError(f"Octopus response exceeded {MAX_PAGES} pages")
        return parse_rates({"results": results}, now=instant)
