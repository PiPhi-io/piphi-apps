"""Inbound requests can assert provisioned identity, never establish it."""

import hmac
import json
import os
from typing import Any

from fastapi import HTTPException, Request

from .manifest import load_manifest
from .store import runtime_context

INTEGRATION_ID = load_manifest()["id"]


def provisioned_integration() -> str:
    return os.getenv("PIPHI_INTEGRATION_ID", INTEGRATION_ID).strip()


def provisioned_container() -> str:
    container = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    auth = runtime_context.auth
    if (
        not provisioned_integration() or not token
        or auth.container_id not in ("", container) or auth.internal_token not in ("", token)
    ):
        return ""
    return container


def require_scope(payload: Any, *, raw: bool = False) -> str:
    container = provisioned_container()
    integration = provisioned_integration()
    if not container:
        raise HTTPException(503, "runtime authentication is not configured")
    pending = [payload]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, dict):
            for key, value in item.items():
                alias = key.lower().replace("_", "").replace("-", "")
                if value is None and not raw:
                    continue
                if alias == "containerid" and value != container:
                    raise HTTPException(403, "invalid runtime scope")
                if alias == "integrationid" and value != integration:
                    raise HTTPException(403, "invalid runtime scope")
                if alias in ("internaltoken", "integrationtoken") and value is not None:
                    raise HTTPException(403, "invalid runtime scope")
            pending.extend(item.values())
    return container


def scoped_json(data: bytes) -> Any:
    # Check before Pydantic can discard extra fields or collapse aliases.
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise HTTPException(403, "duplicate request fields")
        return obj

    payload = json.loads(data, object_pairs_hook=unique)
    require_scope(payload, raw=True)
    return payload


async def authenticate(request: Request) -> None:
    container = require_scope(None)
    tokens = request.headers.getlist("X-PiPhi-Integration-Token")
    expected = os.environ["PIPHI_INTEGRATION_INTERNAL_TOKEN"].strip()
    if len(tokens) != 1 or not hmac.compare_digest(tokens[0].encode(), expected.encode()):
        raise HTTPException(401, "invalid runtime token")
    native = os.getenv("PIPHI_AWAIR_NATIVE_PULL_ONLY") == "true"
    ids = request.headers.getlist("X-Container-Id")
    if (ids or not native) and ids != [container]:
        raise HTTPException(403, "invalid runtime scope")
    integration = provisioned_integration()
    for name, value in (("X-PiPhi-Container-Id", container), ("X-Integration-Id", integration),
                        ("X-PiPhi-Integration-Id", integration)):
        if name in request.headers and request.headers.getlist(name) != [value]:
            raise HTTPException(403, "invalid runtime scope")
    if request.method == "POST" and (body := await request.body()):
        try:
            scoped_json(body)
        except (ValueError, RecursionError) as exc:
            raise HTTPException(400, "invalid request body") from exc
