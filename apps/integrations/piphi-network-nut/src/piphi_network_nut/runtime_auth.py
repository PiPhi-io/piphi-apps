from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterable

from fastapi import HTTPException, Request
from piphi_runtime_kit_python import (
    DEFAULT_RUNTIME_CONTAINER_ID_ENV_NAME,
    DEFAULT_RUNTIME_INTERNAL_TOKEN_ENV_NAME,
    RUNTIME_CONTAINER_ID_HEADER_NAME,
    RUNTIME_INTERNAL_TOKEN_HEADER_NAME,
    RuntimeConfigSnapshot,
)
from pydantic import AliasChoices, Field

from .schemas import DeviceConfig


class ScopedSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))
    configs: list[DeviceConfig] = Field(default_factory=list)


def scoped_config(config: DeviceConfig) -> DeviceConfig:
    container, _ = managed_credentials()
    check_nested_scope(config.model_dump(exclude_unset=True), container)
    return config.model_copy(update={"container_id": container})


def managed_credentials() -> tuple[str, str]:
    container = os.getenv(DEFAULT_RUNTIME_CONTAINER_ID_ENV_NAME, "").strip()
    token = os.getenv(DEFAULT_RUNTIME_INTERNAL_TOKEN_ENV_NAME, "").strip()
    if not container or not token:
        raise HTTPException(503, "Runtime authentication is not configured")
    return container, token


def _single_header(request: Request, name: str) -> str:
    values = request.headers.getlist(name)
    if len(values) != 1 or not values[0].strip() or "," in values[0]:
        raise HTTPException(401, "Complete runtime authentication is required")
    return values[0].strip()


def _check_pairs(pairs: Iterable[tuple[str, object]], container: str) -> None:
    seen = set()
    for key, value in pairs:
        if key in ("container_id", "containerId"):
            if key in seen or value != container:
                raise HTTPException(401, "Runtime container scope does not match payload")
            seen.add(key)


def check_nested_scope(value: object, container: str) -> None:
    if isinstance(value, dict):
        _check_pairs(value.items(), container)
        for child in value.values():
            check_nested_scope(child, container)
    elif isinstance(value, list):
        for child in value:
            check_nested_scope(child, container)


def scoped_json(raw: bytes, container: str):
    # Inspect nested aliases before JSON decoding or model validation drops duplicates.
    def checked_object(pairs):
        _check_pairs(pairs, container)
        return dict(pairs)

    return json.loads(raw, object_pairs_hook=checked_object)


async def authorize_runtime_request(request: Request) -> None:
    container = _single_header(request, RUNTIME_CONTAINER_ID_HEADER_NAME)
    token = _single_header(request, RUNTIME_INTERNAL_TOKEN_HEADER_NAME)
    expected, secret = managed_credentials()
    if not secrets.compare_digest(token.encode(), secret.encode()) or container != expected:
        raise HTTPException(401, "Invalid runtime authentication")
    _check_pairs(request.query_params.multi_items(), expected)
    if request.method == "POST" and (raw := await request.body()):
        try:
            scoped_json(raw, expected)
        except (ValueError, RecursionError) as exc:
            raise HTTPException(422, "Invalid runtime payload") from exc
