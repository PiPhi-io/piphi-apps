"""Core owns the runtime identity; traffic cannot enroll or rotate it."""
from __future__ import annotations

import json
import os
import secrets
from collections.abc import Iterable

from fastapi import Request
from fastapi.responses import JSONResponse

from .settings import INTEGRATION_ID


def provisioned_identity(auth) -> tuple[str, str] | None:
    owner = os.getenv("PIPHI_CONTAINER_ID", "")
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "")
    if not all(v and v.isascii() and v.isprintable() and " " not in v and "," not in v
               for v in (owner, token)):
        return None
    if auth.container_id not in ("", owner) or auth.internal_token not in ("", token):
        return None
    return owner, token


class ScopeMismatch(ValueError):
    pass


def check_scope(pairs: Iterable[tuple[str, object]], owner: str) -> None:
    integration = os.getenv("PIPHI_INTEGRATION_ID") or INTEGRATION_ID
    seen = set()
    for key, value in pairs:
        if key in ("container_id", "containerId"):
            expected = owner
        elif key in ("integration_id", "integrationId"):
            expected = integration
        elif key in ("internal_token", "internalToken"):
            raise ScopeMismatch
        else:
            continue
        if key in seen or value != expected:
            raise ScopeMismatch
        seen.add(key)


def check_saved_scope(value: object, owner: str) -> None:
    if isinstance(value, dict):
        check_scope(value.items(), owner)
        for child in value.values():
            check_saved_scope(child, owner)
    elif isinstance(value, list):
        for child in value:
            check_saved_scope(child, owner)


def scoped_json(raw: bytes, owner: str):
    # Check every object before JSON or model aliases can hide a conflicting claim.
    def checked(pairs):
        check_scope(pairs, owner)
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("Duplicate JSON field")
        return result

    return json.loads(raw, object_pairs_hook=checked)


async def authorize(request: Request, auth) -> JSONResponse | None:
    identity = provisioned_identity(auth)
    if identity is None:
        return JSONResponse({"detail": "runtime authentication is not configured"}, status_code=503)
    owner, token = identity
    tokens = request.headers.getlist("X-PiPhi-Integration-Token")
    if (
        request.headers.getlist("X-Container-Id") != [owner]
        or "X-PiPhi-Container-Id" in request.headers
        or "Authorization" in request.headers
        or len(tokens) != 1
        or not secrets.compare_digest(tokens[0].encode(), token.encode())
    ):
        return JSONResponse({"detail": "invalid runtime authentication"}, status_code=401)
    try:
        check_scope(request.query_params.multi_items(), owner)
        if raw := await request.body():
            scoped_json(raw, owner)
    except ScopeMismatch:
        return JSONResponse({"detail": "invalid runtime scope"}, status_code=401)
    except (ValueError, RecursionError):
        return JSONResponse({"detail": "invalid runtime payload"}, status_code=422)
    request.state.runtime_scope = {
        "container_id": owner,
        "integration_id": os.getenv("PIPHI_INTEGRATION_ID") or INTEGRATION_ID,
    }
    return None
