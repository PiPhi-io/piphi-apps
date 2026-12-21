from __future__ import annotations

import os
import re
from typing import Any

import httpx

SIDECAR_ORIGIN = "http://piphi-modbus-rtu-sidecar:4212"


class SidecarError(RuntimeError):
    pass


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Ambiguous sidecar response")
    return obj


class ModbusSidecarClient:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.base_url = (
            os.getenv("PIPHI_MODBUS_SIDECAR_URL", SIDECAR_ORIGIN) if base_url is None else base_url
        )
        self._token = os.getenv("PIPHI_MODBUS_SIDECAR_TOKEN", "") if token is None else token
        self.timeout_seconds = timeout_seconds

    async def configure(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._request("POST", "/config", json=payload)

    async def deconfigure(self, config_id: str) -> dict[str, Any]:
        if config_id in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9._~:-]+", config_id):
            raise SidecarError("Invalid Modbus sidecar config ID")
        payload = await self._request("POST", f"/deconfigure/{config_id}")
        metadata = payload.get("metadata") if isinstance(payload, dict) else None
        remaining = metadata.get("remaining_configs") if isinstance(metadata, dict) else None
        # A lost reply can make a retry return removed=false (already absent).
        # Accept only the removal contract and unambiguous positive flags.
        # Extra fields could assert a second identity or conflicting outcome.
        if (
            not isinstance(remaining, list)
            or payload.keys() - {"status", "config_id", "removed", "metadata", "ok", "success"}
            or metadata.keys() - {"remaining_configs", "ok", "success"}
            or any(obj.get(flag, True) is not True
                   for obj in (payload, metadata) for flag in ("ok", "success"))
            or not all(isinstance(key, str) for key in remaining)
            or config_id in remaining
            or payload.get("status") != "deconfigured"
            or payload.get("config_id") != config_id
            or type(payload.get("removed")) is not bool
        ):
            raise SidecarError("Invalid Modbus sidecar removal acknowledgement")
        return payload

    async def snapshot(self, config_id: str) -> dict[str, Any]:
        payload = await self._request(
            "GET", "/v1/modbus/snapshot", params={"config_id": config_id}
        )
        if not isinstance(payload, dict) or payload.get("schema_version") != "piphi.modbus.snapshot.v1":
            raise SidecarError("sidecar returned an unsupported snapshot contract")
        return payload

    async def events(self, config_id: str, *, after: int, limit: int = 500) -> dict[str, Any]:
        payload = await self._request(
            "GET",
            "/v1/modbus/events",
            params={"config_id": config_id, "after": after, "limit": limit},
        )
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            raise SidecarError("sidecar returned an invalid event replay contract")
        return payload

    async def refresh(self, config_id: str, point_id: str | None = None) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/v1/modbus/refresh",
            json={"config_id": config_id, **({"point_id": point_id} if point_id else {})},
        )

    async def write(self, config_id: str, point_id: str, value: Any) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/v1/modbus/write",
            json={"config_id": config_id, "point_id": point_id, "value": value},
        )

    async def write_coils(
        self, config_id: str, point_ids: list[str], values: list[bool]
    ) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/v1/modbus/write-coils",
            json={"config_id": config_id, "point_ids": point_ids, "values": values},
        )

    async def _request(self, method: str, path: str, *, params=None, json=None) -> Any:
        # The manifest binds one private service. Neither constructor overrides
        # nor URL normalization may expand the set of credential recipients.
        origins = (SIDECAR_ORIGIN, SIDECAR_ORIGIN + "/")
        token = os.getenv("PIPHI_MODBUS_SIDECAR_TOKEN", "")
        if (
            self.base_url not in origins
            or os.getenv("PIPHI_MODBUS_SIDECAR_URL", SIDECAR_ORIGIN) not in origins
            or self._token != token
            or not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token)
            or token == "replace-with-a-long-random-token"
            or token == os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
        ):
            raise SidecarError("Invalid Modbus sidecar binding")
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout_seconds, trust_env=False, follow_redirects=False
            ) as client:
                response = await client.request(
                    method, f"{SIDECAR_ORIGIN}{path}", params=params, json=json,
                    headers={"Authorization": f"Bearer {token}"},
                )
                response.raise_for_status()
                return response.json(object_pairs_hook=_unique_fields)
        except (httpx.HTTPError, ValueError):
            raise SidecarError("Modbus sidecar dependency request failed") from None
