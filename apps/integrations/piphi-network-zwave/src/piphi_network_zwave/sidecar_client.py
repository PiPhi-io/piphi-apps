from __future__ import annotations

import os
from typing import Any

import httpx

from .settings import DEFAULT_SIDECAR_BASE_URL


class SidecarError(RuntimeError):
    pass


class ZWaveSidecarClient:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.base_url = (
            os.getenv("PIPHI_ZWAVE_SIDECAR_URL", DEFAULT_SIDECAR_BASE_URL) if base_url is None else base_url
        )
        self._token = os.getenv("PIPHI_ZWAVE_SIDECAR_TOKEN", "") if token is None else token
        self.timeout_seconds = timeout_seconds

    async def snapshot(self) -> dict[str, Any]:
        payload = await self._request("GET", "/v1/zwave/snapshot")
        if not isinstance(payload, dict) or payload.get("schema_version") != "piphi.zwave.snapshot.v1":
            raise SidecarError("sidecar returned an unsupported snapshot contract")
        return payload

    async def events(self, *, after: int, limit: int = 500) -> dict[str, Any]:
        payload = await self._request(
            "GET", "/v1/zwave/events", params={"after": after, "limit": limit}
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise SidecarError("sidecar returned an invalid event replay contract")
        return payload

    async def command(
        self,
        *,
        config_id: str,
        command: str,
        params: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = await self._request(
            "POST",
            "/command",
            json={
                "command": command,
                "config_id": config_id,
                "device_id": "zwave-js-service",
                "params": params or {},
            },
            idempotency_key=idempotency_key,
        )
        if not isinstance(payload, dict):
            raise SidecarError("sidecar returned an invalid command response")
        return payload

    async def _request(
        self, method: str, path: str, *, params=None, json=None, idempotency_key: str | None = None
    ) -> Any:
        # Compare raw inputs before parsing and send only to the manifest origin.
        origins = (DEFAULT_SIDECAR_BASE_URL, DEFAULT_SIDECAR_BASE_URL + "/")
        token = os.getenv("PIPHI_ZWAVE_SIDECAR_TOKEN", "")
        if (
            self.base_url not in origins
            or os.getenv("PIPHI_ZWAVE_SIDECAR_URL", DEFAULT_SIDECAR_BASE_URL) not in origins
            or self._token != token
            or not token or not token.isascii() or not token.isprintable()
            or " " in token or "," in token
            or token == "replace-with-a-long-random-token"
            or token == os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
        ):
            raise SidecarError("Invalid Z-Wave sidecar binding")
        headers = {"Authorization": f"Bearer {token}"}
        if idempotency_key:
            headers["X-PiPhi-Idempotency-Key"] = idempotency_key
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, trust_env=False, follow_redirects=False
            ) as client:
                response = await client.request(
                    method, f"{DEFAULT_SIDECAR_BASE_URL}{path}", headers=headers, params=params, json=json
                )
                response.raise_for_status()
                return response.json()
        except (httpx.HTTPError, ValueError):
            raise SidecarError("Z-Wave sidecar dependency request failed") from None
