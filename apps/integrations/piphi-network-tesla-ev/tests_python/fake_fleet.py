"""Deterministic protocol simulator for tests only.

The simulator is based on Tesla Fleet API response envelopes documented at the
provenance URLs in tests/fixtures/provenance.json. It is not live qualification.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

import httpx

ACCOUNT_SUBJECT = "fixture-account-subject"
VIN = "5YJ3E1EA7LF000001"
PRODUCT_ID = "vehicle-product-1001"


class ControlledClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        self.monotonic_value = 1_000.0

    def now(self) -> datetime:
        return self.current

    def time(self) -> float:
        return self.current.timestamp()

    def monotonic(self) -> float:
        return self.monotonic_value

    async def sleep(self, seconds: float) -> None:
        self.advance(seconds)
        await asyncio.sleep(0)

    def advance(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)
        self.monotonic_value += seconds


def _jwt(subject: str, *, scopes: list[str], region: str = "NA") -> str:
    encode = lambda value: base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode().rstrip("=")
    return f"{encode({'alg': 'none', 'typ': 'JWT'})}.{encode({'sub': subject, 'scp': scopes, 'ou_code': region})}."


class FakeFleetTransport(httpx.AsyncBaseTransport):
    """Stateful HTTP-level simulator that does not mirror client methods."""

    def __init__(self, clock: ControlledClock | None = None) -> None:
        self.clock = clock or ControlledClock()
        self.requests: list[dict[str, Any]] = []
        self.failures: dict[str, deque[tuple[int, dict[str, Any], dict[str, str]]]] = defaultdict(deque)
        self.vehicle_state = "asleep"
        self.woken = False
        self.hide_private = False
        self.refresh_generation = 0
        self.valid_refresh_token = "fixture-refresh-0"
        self.valid_access_token = ""
        self.revoked = False

    def inject(
        self,
        path: str,
        status: int,
        payload: dict[str, Any],
        headers: dict[str, str] | None = None,
    ) -> None:
        self.failures[path].append((status, payload, headers or {}))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        self.requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "path": request.url.path,
                "query": dict(request.url.params),
                "authorization": request.headers.get("authorization"),
                "body": body.decode(),
            }
        )
        if self.failures[request.url.path]:
            status, payload, headers = self.failures[request.url.path].popleft()
            return httpx.Response(status, json=payload, headers=headers, request=request)
        if request.url.path == "/oauth2/v3/token":
            return self._token(request, body)
        if request.url.host not in {
            "fleet-api.prd.na.vn.cloud.tesla.com",
            "fleet-api.prd.eu.vn.cloud.tesla.com",
            "fleet-api.prd.cn.vn.cloud.tesla.cn",
        }:
            return httpx.Response(421, json={"error": "destination denied"}, request=request)
        if self.revoked or request.headers.get("authorization", "") != f"Bearer {self.valid_access_token}":
            return httpx.Response(401, json={"error": "unauthorized"}, request=request)
        path = request.url.path
        summary = {
            "id": PRODUCT_ID,
            "id_s": PRODUCT_ID,
            "vehicle_id": 1001,
            "vin": VIN,
            "display_name": "Qualification Tesla",
            "state": self.vehicle_state,
            "in_service": False,
            "granular_access": {"hide_private": self.hide_private},
        }
        if path == "/api/1/vehicles":
            return httpx.Response(
                200,
                json={"response": [summary], "pagination": {"next": None}},
                request=request,
            )
        if path == f"/api/1/vehicles/{VIN}":
            if self.woken:
                summary["timestamp"] = int(self.clock.time() * 1000)
            return httpx.Response(200, json={"response": summary}, request=request)
        timestamp = int(self.clock.time() * 1000)
        data = {
            "state": self.vehicle_state,
            "charge_state": {
                "timestamp": timestamp,
                "battery_level": 74,
                "usable_battery_level": 72,
                "charging_state": "Disconnected",
                "battery_range": 221.5,
                "conn_charge_cable": "<invalid>",
            },
            "climate_state": {"timestamp": timestamp, "inside_temp": 20.5, "outside_temp": 16.0},
            "vehicle_state": {"timestamp": timestamp, "locked": True, "odometer": 12345.6},
        }
        if path == f"/api/1/vehicles/{VIN}/vehicle_data_cached":
            return httpx.Response(200, json={"response": data}, request=request)
        if path == f"/api/1/vehicles/{VIN}/vehicle_data":
            if self.vehicle_state != "online":
                return httpx.Response(408, json={"error": "vehicle offline"}, request=request)
            endpoints = request.url.params.get("endpoints", "")
            if "location_data" in endpoints:
                data["drive_state"] = {
                    "timestamp": timestamp,
                    "latitude": 33.4,
                    "longitude": -84.4,
                    "heading": 180,
                    "speed": 0,
                    "shift_state": "P",
                }
            return httpx.Response(200, json={"response": data}, request=request)
        if path == f"/api/1/vehicles/{VIN}/wake_up" and request.method == "POST":
            self.woken = True
            self.vehicle_state = "online"
            return httpx.Response(200, json={"response": {**summary, "state": "online"}}, request=request)
        return httpx.Response(404, json={"error": "not found"}, request=request)

    def _token(self, request: httpx.Request, body: bytes) -> httpx.Response:
        form = parse_qs(body.decode())
        grant = form.get("grant_type", [""])[0]
        if grant == "authorization_code":
            if form.get("code", [""])[0] != "fixture-code" or not form.get("code_verifier", [""])[0]:
                return httpx.Response(400, json={"error": "invalid_auth_code"}, request=request)
        elif grant == "refresh_token":
            if form.get("refresh_token", [""])[0] != self.valid_refresh_token or self.revoked:
                return httpx.Response(401, json={"error": "login_required"}, request=request)
        else:
            return httpx.Response(400, json={"error": "unsupported_grant_type"}, request=request)
        self.refresh_generation += 1
        self.valid_refresh_token = f"fixture-refresh-{self.refresh_generation}"
        scopes = ["openid", "offline_access", "vehicle_device_data", "vehicle_cmds", "vehicle_location"]
        self.valid_access_token = _jwt(ACCOUNT_SUBJECT, scopes=scopes)
        return httpx.Response(
            200,
            json={
                "access_token": self.valid_access_token,
                "refresh_token": self.valid_refresh_token,
                "expires_in": 3600,
                "scope": " ".join(scopes),
                "token_type": "Bearer",
            },
            request=request,
        )
