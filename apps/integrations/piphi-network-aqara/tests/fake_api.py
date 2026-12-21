"""Deterministic network-isolated Aqara protocol simulator.

The frozen envelopes are synthetic adaptations of the official Aqara Open API
documentation listed in tests/fixtures/provenance.json. This is simulator
evidence, never live account or device qualification.
"""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

import httpx


def run_with_injected_peer() -> None:
    from piphi_network_aqara.app import main, set_oauth_transport
    from piphi_network_aqara.cloud.client import AqaraCloudClient
    from piphi_network_aqara.runtime import set_cloud_client

    peer = FakeAqaraTransport()
    set_cloud_client(AqaraCloudClient(
        http_client=httpx.AsyncClient(transport=peer),
        test_api_base_url="https://fixture.invalid",
        nonce_factory=lambda _size: "fixture-nonce",
        wall_clock=peer.clock.time,
        sleeper=peer.clock.sleep,
    ))
    set_oauth_transport(peer)
    main()


class ControlledClock:
    def __init__(self) -> None:
        self.current = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
        self.monotonic_value = 1_000.0

    def time(self) -> float:
        return self.current.timestamp()

    def monotonic(self) -> float:
        return self.monotonic_value

    async def sleep(self, seconds: float) -> None:
        self.current += timedelta(seconds=seconds)
        self.monotonic_value += seconds
        await asyncio.sleep(0)


class FakeAqaraTransport(httpx.AsyncBaseTransport):
    def __init__(self, clock: ControlledClock | None = None) -> None:
        self.clock = clock or ControlledClock()
        self.requests: list[dict[str, Any]] = []
        self.failures: dict[str, deque[tuple[int, dict[str, Any], dict[str, str]]]] = defaultdict(deque)
        self.access_token = "fixture-access-token"
        self.refresh_token = "fixture-refresh-token"
        self.open_id = "fixture-open-id"

    def inject(self, intent: str, status: int, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        self.failures[intent].append((status, payload, headers or {}))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        if request.url.path == "/v3.0/open/access_token":
            form = parse_qs(body.decode())
            self.requests.append({"path": request.url.path, "form": form})
            if form.get("code", [""])[0] != "fixture-code":
                return httpx.Response(400, json={"error": "invalid_grant"}, request=request)
            return httpx.Response(
                200,
                json={
                    "access_token": self.access_token,
                    "refresh_token": self.refresh_token,
                    "openId": self.open_id,
                    "expires_in": 3600,
                },
                request=request,
            )
        try:
            payload = json.loads(body)
        except ValueError:
            return httpx.Response(400, json={"code": 1, "message": "invalid json"}, request=request)
        intent = str(payload.get("intent") or "")
        self.requests.append({"path": request.url.path, "intent": intent, "payload": payload})
        if self.failures[intent]:
            status, value, headers = self.failures[intent].popleft()
            return httpx.Response(status, json=value, headers=headers, request=request)
        if intent not in {"config.auth.getToken", "config.auth.refreshToken"}:
            if request.headers.get("Accesstoken") != self.access_token:
                return httpx.Response(401, json={"code": 401, "message": "unauthorized"}, request=request)
        result: Any
        if intent == "config.auth.refreshToken":
            result = {
                "accessToken": self.access_token,
                "refreshToken": self.refresh_token,
                "openId": self.open_id,
                "expiresIn": "3600",
            }
        elif intent == "query.device.info":
            result = {
                "data": [{"did": "fixture-device-1", "deviceName": "Fixture Sensor", "model": "lumi.sensor_ht.fixture", "state": 1}],
                "totalCount": 1,
            }
        elif intent == "query.resource.info":
            result = [
                {"resourceId": "0.1.85", "name": "Temperature", "access": 1, "model": "lumi.sensor_ht.fixture"},
                {"resourceId": "0.2.85", "name": "Humidity", "access": 1, "model": "lumi.sensor_ht.fixture"},
            ]
        elif intent == "query.resource.value":
            result = [
                {"subjectId": "fixture-device-1", "resourceId": "0.1.85", "value": "21.5", "timeStamp": 1795867200000},
                {"subjectId": "fixture-device-1", "resourceId": "0.2.85", "value": "48", "timeStamp": 1795867200000},
            ]
        elif intent == "spec.query.qlinkmodel.config":
            result = {"data": {"lumi.sensor_ht.fixture": {"endpoints": []}}}
        elif intent == "spec.query.trait":
            result = {"data": []}
        elif intent in {"config.resource.subscribe", "config.resource.unsubscribe", "spec.config.trait.subscribe", "spec.config.trait.unsubscribe"}:
            result = {}
        else:
            return httpx.Response(400, json={"code": 400, "message": "unsupported fixture intent"}, request=request)
        return httpx.Response(200, json={"code": 0, "message": "Success", "result": result}, request=request)
