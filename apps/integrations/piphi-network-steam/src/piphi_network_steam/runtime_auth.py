"""Managed identity is provisioned by Core, never learned from requests."""

from __future__ import annotations

import hmac
import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from piphi_runtime_kit_python import resolve_runtime_config_snapshot_path

_bound_identity: tuple[str, str] | None = None
_restart_required = False


def identity() -> tuple[str, str]:
    global _restart_required
    owner = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    if _bound_identity is not None and _bound_identity != (owner, token):
        _restart_required = True
    if _restart_required:
        raise RuntimeError("runtime identity changed; restart required")
    if not owner or not token:
        raise RuntimeError("runtime identity is not configured")
    return owner, token


def bind_identity() -> None:
    global _bound_identity
    _bound_identity = identity()


def release_identity() -> None:
    global _bound_identity, _restart_required
    _bound_identity = None
    _restart_required = False


def provider_owner() -> str:
    try:
        return identity()[0]
    except RuntimeError as exc:
        raise HTTPException(503, "runtime identity unavailable") from exc


def check_scope(key: str, value: Any, owner: str, token: str) -> None:
    if key in {"container_id", "containerId", "containerID"} and value != owner:
        raise PermissionError("runtime container mismatch")
    if key in {"internal_token", "internalToken"} and (
        not isinstance(value, str) or not hmac.compare_digest(value.encode(), token.encode())
    ):
        raise PermissionError("runtime credential mismatch")


def scoped_json(raw: bytes, owner: str, token: str) -> Any:
    # Check every occurrence before JSON or model aliases can discard a conflict.
    def checked(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            check_scope(key, value, owner, token)
            if key in result:
                raise PermissionError("duplicate JSON field")
            result[key] = value
        return result

    return json.loads(raw, object_pairs_hook=checked)


async def rehydrate_scoped(
    rehydrate: Callable[..., Awaitable[Any]], client: httpx.AsyncClient, **kwargs: Any
) -> None:
    """Guard only the SDK fetch, before response.json() projects rows to config_data."""
    owner, token = identity()

    class CoreFetch:
        rejected = False

        async def get(self, url: str, **options: Any) -> httpx.Response:
            headers = httpx.Headers(options["headers"])
            if (
                headers.get_list("X-Container-Id") != [owner]
                or headers.get_list("X-PiPhi-Integration-Token") != [token]
                or options["params"].get("container_id") != owner
            ):
                self.rejected = True
                raise PermissionError("invalid Core fetch identity")
            response = await client.get(url, **options)
            if response.is_success:
                self.rejected = True
                rows = scoped_json(response.content, owner, token)
                if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                    raise PermissionError("invalid Core config rows")
                self.rejected = False
            return response

    fetch = CoreFetch()
    await rehydrate(client=fetch, **kwargs)
    # The SDK normally treats fetch exceptions as offline fallback.
    if fetch.rejected:
        raise PermissionError("invalid Core config scope")


def check_startup() -> None:
    owner, token = identity()
    path = resolve_runtime_config_snapshot_path(container_id=owner)
    try:
        scoped_json(path.read_bytes(), owner, token)
    except (FileNotFoundError, json.JSONDecodeError):
        # The runtime kit treats absent or malformed snapshots as a cache miss.
        pass


def check_snapshot(snapshot: Any) -> None:
    scoped_json(snapshot.model_dump_json(exclude_none=True).encode(), *identity())


async def authenticate(request: Request) -> JSONResponse | None:
    try:
        owner, token = identity()
    except RuntimeError:
        return JSONResponse({"detail": "runtime identity is not configured"}, status_code=503)
    tokens = request.headers.getlist("X-PiPhi-Integration-Token")
    if (
        len(tokens) != 1
        or not hmac.compare_digest(tokens[0].encode(), token.encode())
        or request.headers.getlist("X-Container-Id") != [owner]
    ):
        return JSONResponse({"detail": "invalid runtime identity"}, status_code=401)
    try:
        for key, value in request.query_params.multi_items():
            check_scope(key, value, owner, token)
        raw = await request.body()
        if identity() != (owner, token):
            return JSONResponse({"detail": "runtime identity changed"}, status_code=503)
        if raw:
            scoped_json(raw, owner, token)
    except PermissionError:
        return JSONResponse({"detail": "runtime scope mismatch"}, status_code=403)
    except (ValueError, RecursionError):
        return JSONResponse({"detail": "invalid JSON"}, status_code=400)
    except RuntimeError:
        return JSONResponse({"detail": "runtime identity unavailable"}, status_code=503)
    return None
