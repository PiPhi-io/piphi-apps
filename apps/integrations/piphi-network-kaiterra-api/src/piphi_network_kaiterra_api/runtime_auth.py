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

from .kaiterra import approved_base_url


class ScopedSnapshot(RuntimeConfigSnapshot):
    container_id: str = Field(validation_alias=AliasChoices("container_id", "containerId"))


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
    for key, value in pairs:
        if key in ("container_id", "containerId"):
            if key in seen or value != container:
                raise HTTPException(401, "Runtime container scope does not match payload")
            seen.add(key)


def scoped_json(raw: bytes, container: str, *, check_endpoint: bool = True):
    # Validate each object before decoding collapses duplicate keys or aliases.
    def checked_object(pairs):
        _check_pairs(pairs, container)
        if check_endpoint:
            for key, value in pairs:
                if key in ("base_url", "baseUrl"):
                    try:
                        approved_base_url(value)
                    except ValueError:
                        raise HTTPException(422, "Invalid Kaiterra endpoint") from None
        return dict(pairs)

    return json.loads(raw, object_pairs_hook=checked_object)


async def authorize_runtime_request(request: Request) -> None:
    container = _single_header(request, RUNTIME_CONTAINER_ID_HEADER_NAME)
    token = _single_header(request, RUNTIME_INTERNAL_TOKEN_HEADER_NAME)
    expected, secret = managed_credentials()
    if not expected or not secret:
        raise HTTPException(503, "Runtime authentication is not configured")
    if not secrets.compare_digest(token.encode(), secret.encode()) or container != expected:
        raise HTTPException(401, "Invalid runtime authentication")
    _check_pairs(request.query_params.multi_items(), expected)
    if request.method == "POST":
        try:
            scoped_json(
                await request.body(), expected,
                check_endpoint=request.url.path.rstrip("/") in {"/config", "/config/sync", "/discover"},
            )
        except (json.JSONDecodeError, UnicodeDecodeError):
            # FastAPI handles malformed bodies via the sanitized validation handler.
            pass


def check_snapshot_scope(snapshot: RuntimeConfigSnapshot) -> None:
    container, token = managed_credentials()
    if not container or not token or snapshot.container_id != container:
        raise HTTPException(401, "Invalid runtime snapshot scope")

    def check_nested(value):
        if isinstance(value, dict):
            _check_pairs(value.items(), container)
            for child in value.values():
                check_nested(child)
        elif isinstance(value, list):
            for child in value:
                check_nested(child)

    check_nested(snapshot.model_dump(exclude_unset=True))
