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
)


def managed_credentials() -> tuple[str, str]:
    return (
        os.getenv(DEFAULT_RUNTIME_CONTAINER_ID_ENV_NAME, "").strip(),
        os.getenv(DEFAULT_RUNTIME_INTERNAL_TOKEN_ENV_NAME, "").strip(),
    )


def _single_header(request: Request, name: str) -> str:
    values = request.headers.getlist(name)
    if len(values) != 1 or not values[0].strip() or "," in values[0]:
        raise HTTPException(status_code=401, detail="Invalid runtime authentication")
    return values[0].strip()


def authorize_runtime_request(request: Request) -> str:
    container = _single_header(request, RUNTIME_CONTAINER_ID_HEADER_NAME)
    token = _single_header(request, RUNTIME_INTERNAL_TOKEN_HEADER_NAME)
    expected_container, expected_token = managed_credentials()
    if not expected_container or not expected_token:
        raise HTTPException(status_code=503, detail="Runtime authentication is not configured")
    if not secrets.compare_digest(token.encode(), expected_token.encode()) or container != expected_container:
        raise HTTPException(status_code=401, detail="Invalid runtime authentication")
    return expected_container


def _check_scope_pairs(pairs: Iterable[tuple[str, object]], container: str) -> None:
    seen = set()
    for key, value in pairs:
        if key not in ("container_id", "containerId"):
            continue
        if key in seen or value != container:
            raise HTTPException(status_code=401, detail="Invalid runtime container scope")
        seen.add(key)


def check_restored_scope(value: object, container: str) -> None:
    if isinstance(value, dict):
        _check_scope_pairs(value.items(), container)
        for child in value.values():
            check_restored_scope(child, container)
    elif isinstance(value, list):
        for child in value:
            check_restored_scope(child, container)


async def check_request_scope(request: Request, container: str) -> None:
    # Inspect pairs before JSON decoding collapses duplicates or models discard aliases.
    _check_scope_pairs(request.query_params.multi_items(), container)
    if request.method == "POST":
        try:
            json.loads(await request.body(), object_pairs_hook=lambda pairs: _check_scope_pairs(pairs, container))
        except (json.JSONDecodeError, UnicodeDecodeError):
            # FastAPI handles malformed bodies with the sanitized validation handler.
            pass
