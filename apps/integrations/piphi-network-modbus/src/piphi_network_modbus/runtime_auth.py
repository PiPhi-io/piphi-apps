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

    def bind_configs(self) -> ScopedSnapshot:
        # Explicit scope was checked before parsing; inherit it for omitted fields.
        return self.model_copy(update={"configs": [
            config.model_copy(update={"container_id": self.container_id}) for config in self.configs
        ]})


def managed_credentials() -> tuple[str, str]:
    return (
        os.getenv(DEFAULT_RUNTIME_CONTAINER_ID_ENV_NAME, "").strip(),
        os.getenv(DEFAULT_RUNTIME_INTERNAL_TOKEN_ENV_NAME, "").strip(),
    )


def _single_header(request: Request, name: str) -> str:
    values = request.headers.getlist(name)
    if len(values) != 1 or not values[0].strip() or "," in values[0]:
        raise HTTPException(401, "Complete runtime authentication is required")
    return values[0].strip()


def _check_pairs(pairs: Iterable[tuple[str, object]], container: str) -> None:
    seen = set()
    installed = os.getenv("PIPHI_INTEGRATION_ID", "").strip()
    for key, value in pairs:
        if installed and key in ("integration_id", "integrationId") and value != installed:
            raise HTTPException(401, "Runtime installation does not match payload")
        if key in ("container_id", "containerId"):
            if key in seen or value != container:
                raise HTTPException(401, "Runtime container scope does not match payload")
            seen.add(key)


def scoped_json(raw: bytes, container: str):
    # Check every object before JSON decoding collapses duplicate keys.
    def checked_object(pairs):
        _check_pairs(pairs, container)
        if len(dict(pairs)) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return dict(pairs)

    return json.loads(raw, object_pairs_hook=checked_object)


async def authorize_runtime_request(request: Request) -> None:
    expected, secret = managed_credentials()
    if not expected or not secret:
        raise HTTPException(503, "Runtime authentication is not configured")
    container = _single_header(request, RUNTIME_CONTAINER_ID_HEADER_NAME)
    token = _single_header(request, RUNTIME_INTERNAL_TOKEN_HEADER_NAME)
    if not secrets.compare_digest(token.encode(), secret.encode()) or container != expected:
        raise HTTPException(401, "Invalid runtime authentication")
    _check_pairs(request.query_params.multi_items(), expected)
    if request.method == "POST" and (body := await request.body()):
        try:
            scoped_json(body, expected)
        except (ValueError, RecursionError):
            raise HTTPException(422, "Invalid request body") from None
    request.state.container_id = expected
