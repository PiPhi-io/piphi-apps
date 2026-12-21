from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterable

from fastapi import HTTPException, Request
from httpx import AsyncClient
from piphi_runtime_kit_python import (
    DEFAULT_RUNTIME_CONTAINER_ID_ENV_NAME,
    DEFAULT_RUNTIME_INTERNAL_TOKEN_ENV_NAME,
    RUNTIME_CONTAINER_ID_HEADER_NAME,
    RUNTIME_INTERNAL_TOKEN_HEADER_NAME,
    RuntimeConfigSnapshot,
    build_runtime_auth_headers,
    build_runtime_config_snapshot_from_core_rows,
    resolve_core_base_url,
)
from piphi_runtime_kit_python.runtime.config_sync import CORE_RUNTIME_CONFIG_FETCH_PATH
from pydantic import AliasChoices, Field, field_validator, model_validator

from .schemas import DeviceConfig


class ScopedConfig(DeviceConfig):
    @model_validator(mode="before")
    @classmethod
    def normalize_identity(cls, data):
        if not isinstance(data, dict):
            return data
        data = data.copy()
        _check_config_identity(data)
        for key, alias in (("container_id", "containerId"), ("config_id", "configId")):
            if alias in data:
                if key in data and data[key] != data[alias]:
                    raise ValueError("Conflicting identity")
                data[key] = data.pop(alias)
        return data


class ScopedSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))
    configs: list[ScopedConfig]

    @field_validator("configs")
    @classmethod
    def unique_configs(cls, configs: list[DeviceConfig]) -> list[DeviceConfig]:
        ids = {config.config_id or config.id for config in configs}
        if len(ids) != len(configs) or any(not key.strip() for key in ids):
            raise ValueError("Invalid configuration identity")
        return configs


def managed_credentials() -> tuple[str, str]:
    return (
        os.getenv(DEFAULT_RUNTIME_CONTAINER_ID_ENV_NAME, "").strip(),
        os.getenv(DEFAULT_RUNTIME_INTERNAL_TOKEN_ENV_NAME, "").strip(),
    )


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


def _check_config_identity(envelope: dict, expected: str | None = None) -> None:
    for key in ("id", "config_id", "configId"):
        if key not in envelope:
            continue
        value = envelope[key]
        if not isinstance(value, str) or not value.strip() or (expected is not None and value != expected):
            raise ValueError("Invalid configuration identity")
        expected = value


async def authorize_runtime_request(request: Request) -> None:
    container, token = managed_credentials()
    if not container or not token:
        raise HTTPException(503, "runtime authentication is not configured")
    if getattr(request.app.state, "owner", (container, token)) != (container, token):
        raise HTTPException(503, "Runtime identity changed")
    supplied_id = _header(request, RUNTIME_CONTAINER_ID_HEADER_NAME)
    supplied_token = _header(request, RUNTIME_INTERNAL_TOKEN_HEADER_NAME)
    if supplied_id != container or not secrets.compare_digest(supplied_token.encode(), token.encode()):
        raise HTTPException(401, "Invalid runtime authentication")
    _check_scope(request.query_params.multi_items(), container)
    if body := await request.body():
        try:
            payload = _scoped_json(body, container)
            path = request.url.path
            if isinstance(payload, dict) and path in ("/config", "/config/sync", "/deconfigure"):
                _check_config_identity(payload)
                if path == "/config/sync" and isinstance(payload.get("configs"), list):
                    for item in payload["configs"]:
                        if isinstance(item, dict):
                            _check_config_identity(item)
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid request body") from None
    if managed_credentials() != (container, token):
        raise HTTPException(503, "Runtime identity changed")
    request.state.container_id = container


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
            raise ValueError("Invalid Core configuration batch")
        # The database key owns the envelope. Nested device IDs are independent.
        config_id = row.get("config_id")
        if not isinstance(config_id, str):
            raise ValueError("Invalid Core configuration identity")
        _check_config_identity(row, config_id)
        _check_config_identity(row["config_data"], config_id)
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
        rows, container_id=container, config_model=ScopedConfig, snapshot_model=ScopedSnapshot,
    )
    snapshot.generation = generations.pop()
    return snapshot
