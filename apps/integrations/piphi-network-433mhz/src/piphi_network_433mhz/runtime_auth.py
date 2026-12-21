from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterable
from uuid import UUID

from fastapi import HTTPException, Request
from httpx import AsyncClient
from piphi_runtime_kit_python import (
    DEFAULT_RUNTIME_CONTAINER_ID_ENV_NAME,
    DEFAULT_RUNTIME_INTERNAL_TOKEN_ENV_NAME,
    RUNTIME_CONTAINER_ID_HEADER_NAME,
    RUNTIME_INTERNAL_TOKEN_HEADER_NAME,
    RuntimeConfig,
    RuntimeConfigSnapshot,
    build_runtime_auth_headers,
    build_runtime_config_snapshot_from_core_rows,
    resolve_core_base_url,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH
from pydantic import AliasChoices, Field, field_validator

BRIDGE_HEADER = "X-PiPhi-Bridge-Token"
INTEGRATION_ID = "piphi-network-433mhz"


def installed_integration() -> str | None:
    return os.getenv("PIPHI_INTEGRATION_ID", "").strip() or None


def _configuration_scope(envelope: dict) -> str | None:
    keys = [key for key in ("integration_id", "integrationId") if key in envelope]
    if not keys:
        return None
    if len(keys) != 1:
        raise ValueError("Duplicate integration identity")
    value = envelope[keys[0]]
    installed = installed_integration()
    if not isinstance(value, str) or (installed and value != installed):
        raise HTTPException(401, "Invalid integration scope")
    if not installed and value != INTEGRATION_ID:
        # Older Core versions provide the installation UUID only on configuration.
        try:
            if str(UUID(value)) != value:
                raise ValueError
        except ValueError:
            raise HTTPException(401, "Invalid integration scope") from None
    return value


class Rtl433DeviceConfig(RuntimeConfig):
    profile: str = "auto"
    model: str = Field(min_length=1)
    station_id: str = Field(min_length=1)
    channel: str | None = None
    alias: str | None = None


class ScopedSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))
    integration_id: str | None = Field(
        default=None, validation_alias=AliasChoices("integration_id", "integrationId")
    )
    generation: int | None = Field(default=None, strict=True, ge=0)
    configs: list[Rtl433DeviceConfig]

    @field_validator("configs")
    @classmethod
    def unique_configs(cls, configs: list[Rtl433DeviceConfig]) -> list[Rtl433DeviceConfig]:
        ids = {config.config_id or config.id for config in configs}
        if len(ids) != len(configs) or any(not key.strip() for key in ids):
            raise ValueError("Invalid configuration identity")
        return configs


def managed_credentials() -> tuple[str, str]:
    container = os.getenv(DEFAULT_RUNTIME_CONTAINER_ID_ENV_NAME, "").strip()
    token = os.getenv(DEFAULT_RUNTIME_INTERNAL_TOKEN_ENV_NAME, "").strip()
    if secrets.compare_digest(token.encode(), os.getenv("RTL433_INGEST_TOKEN", "").strip().encode()):
        return "", ""
    return container, token


def _header(request: Request, name: str) -> str:
    values = request.headers.getlist(name)
    if len(values) != 1 or not values[0].strip() or "," in values[0]:
        raise HTTPException(401, "Invalid runtime authentication")
    return values[0]


def _check_scope(pairs: Iterable[tuple[str, object]], container: str) -> None:
    seen = set()
    for key, value in pairs:
        if key in ("container_id", "containerId"):
            if key in seen or value != container:
                raise HTTPException(401, "Invalid runtime container scope")
            seen.add(key)


def _scoped_json(raw: bytes, container: str):
    # Check every object before JSON decoding or model aliases erase conflicts.
    def checked_object(pairs):
        _check_scope(pairs, container)
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate JSON field")
        return obj

    return json.loads(raw, object_pairs_hook=checked_object)


def _check_config_identity(envelope: dict, expected: str | None = None) -> str | None:
    for key in ("id", "config_id", "configId"):
        if key not in envelope:
            continue
        value = envelope[key]
        if not isinstance(value, str) or not value.strip() or (expected is not None and value != expected):
            raise ValueError("Invalid configuration identity")
        expected = value
    return expected


def removal_target(request: Request, target: str | None) -> tuple[str, str | None]:
    """Reconcile the legacy path with Core's outer and nested identities."""
    payload = getattr(request.state, "removal_body", {})
    if not isinstance(payload, dict) or not isinstance(payload.get("config", {}), dict):
        raise HTTPException(422, "Invalid deconfigure request")
    config_keys = ("config_id", "configId")
    container_keys = ("container_id", "containerId")
    integration_keys = ("integration_id", "integrationId")
    if any(key in request.query_params for key in ("id", *config_keys, *integration_keys)):
        raise HTTPException(422, "Unexpected deconfigure query identity")
    if all(key in request.query_params for key in container_keys):
        raise HTTPException(422, "Duplicate container scope")
    # Only Core's nested config carries both id and config_id.
    if "id" in payload and any(key in payload for key in config_keys):
        raise HTTPException(422, "Duplicate configuration identity")
    integration = None
    for envelope in (payload, payload.get("config", {})):
        aliases = (config_keys, container_keys, integration_keys)
        if any(a in envelope and b in envelope for a, b in aliases):
            raise HTTPException(422, "Duplicate deconfigure alias")
        try:
            target = _check_config_identity(envelope, target)
        except ValueError:
            raise HTTPException(422, "Invalid configuration identity") from None
        for key in integration_keys:
            if key in envelope:
                value = envelope[key]
                if not isinstance(value, str) or not value or integration not in (None, value):
                    raise HTTPException(401, "Invalid integration scope")
                integration = value
    if not target or target.strip() != target:
        raise HTTPException(422, "Invalid configuration identity")
    return target, integration


async def authorize_runtime_request(request: Request, max_packet_bytes: int) -> tuple[str, str]:
    container, token = managed_credentials()
    if not container or not token:
        raise HTTPException(503, "runtime authentication is not configured")
    bridge_token = os.getenv("RTL433_INGEST_TOKEN", "").strip()
    ingest = request.url.path == "/ingest/rtl433"
    if ingest:
        if not bridge_token:
            raise HTTPException(503, "rtl_433 ingest authentication is not configured")
        if (RUNTIME_CONTAINER_ID_HEADER_NAME in request.headers
                or RUNTIME_INTERNAL_TOKEN_HEADER_NAME in request.headers
                or not secrets.compare_digest(_header(request, BRIDGE_HEADER).encode(), bridge_token.encode())):
            raise HTTPException(401, "Invalid bridge authentication")
    else:
        supplied_id = _header(request, RUNTIME_CONTAINER_ID_HEADER_NAME)
        supplied_token = _header(request, RUNTIME_INTERNAL_TOKEN_HEADER_NAME)
        if (BRIDGE_HEADER in request.headers or supplied_id != container
                or not secrets.compare_digest(supplied_token.encode(), token.encode())):
            raise HTTPException(401, "Invalid runtime authentication")
    _check_scope(request.query_params.multi_items(), container)
    body = await request.body()
    if ingest and len(body) > max_packet_bytes:
        raise HTTPException(413, "rtl_433 packet exceeds the configured size limit")
    if body:
        try:
            payload = _scoped_json(body, container)
            path = request.url.path
            if path == "/deconfigure" or path.startswith("/deconfigure/"):
                request.state.removal_body = payload
            if isinstance(payload, dict) and path in ("/config", "/config/sync"):
                _check_config_identity(payload)
                _configuration_scope(payload)
                if path == "/config/sync" and isinstance(payload.get("configs"), list):
                    for item in payload["configs"]:
                        if isinstance(item, dict):
                            _check_config_identity(item)
                            _configuration_scope(item)
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid request body") from None
    if (container, token) != managed_credentials():
        raise HTTPException(503, "Runtime authentication changed")
    return container, token


async def fetch_authorized_snapshot(client: AsyncClient, container: str, token: str) -> ScopedSnapshot | None:
    # A mounted snapshot cannot authorize device access or establish a generation.
    response = await client.get(
        f"{resolve_core_base_url('http://127.0.0.1:31419')}{CORE_RUNTIME_CONFIG_FETCH_PATH}",
        params={"container_id": container},
        headers=build_runtime_auth_headers(container_id=container, internal_token=token),
        timeout=10.0,
        follow_redirects=False,
    )
    if response.status_code != 200 or managed_credentials() != (container, token):
        return None
    rows = _scoped_json(response.content, container)
    if not isinstance(rows, list) or not rows:
        return None
    generations = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("config_data"), dict):
            raise TypeError("Invalid Core configuration batch")
        # The database key owns the envelope. Nested device IDs are independent.
        config_id = row.get("config_id")
        if not isinstance(config_id, str):
            raise TypeError("Invalid Core configuration identity")
        _check_config_identity(row, config_id)
        _check_config_identity(row["config_data"], config_id)
        scope = _configuration_scope(row)
        device_scope = _configuration_scope(row["config_data"])
        if scope and device_scope and scope != device_scope:
            raise ValueError("Conflicting integration identity")
        if scope and not device_scope:
            row["config_data"]["integration_id"] = scope
        delivery = row.get("runtime_delivery", {})
        if row.get("active", True) is not True or not isinstance(delivery, dict):
            raise ValueError("Invalid Core delivery metadata")
        generation = delivery.get("desired_generation")
        if generation is not None and (type(generation) is not int or generation < 0):
            raise ValueError("Invalid Core generation")
        generations.add(generation)
    if len(generations) != 1:
        raise ValueError("Inconsistent Core generation")
    snapshot = build_runtime_config_snapshot_from_core_rows(
        rows, container_id=container, config_model=Rtl433DeviceConfig, snapshot_model=ScopedSnapshot,
    )
    snapshot.generation = generations.pop()
    return snapshot
