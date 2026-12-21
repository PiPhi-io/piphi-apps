"""Only provisioning establishes runtime identity; request fields are assertions."""

import hmac
import json
import os
from typing import Any

from fastapi import HTTPException, Request

from .settings import INTEGRATION_ID


class DuplicateField(ValueError):
    """The request or stored snapshot has ambiguous JSON fields."""


def unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise DuplicateField()
    return obj


def provisioned_integration() -> str:
    return os.getenv("PIPHI_INTEGRATION_ID", INTEGRATION_ID).strip()


def provisioned_container(auth) -> str:
    container = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    if (
        not provisioned_integration() or not token
        or auth.container_id not in ("", container) or auth.internal_token not in ("", token)
    ):
        return ""
    return container


def matches_scope(payload: Any, container: str, *, raw: bool = False) -> bool:
    integration = provisioned_integration()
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
                    return False
                if alias == "integrationid" and value != integration:
                    return False
                if alias in ("internaltoken", "integrationtoken") and value is not None:
                    return False
            pending.extend(item.values())
    return bool(container)


async def authenticate(request: Request, auth) -> None:
    container = provisioned_container(auth)
    if not container:
        raise HTTPException(503, "runtime authentication is not configured")
    tokens = request.headers.getlist("X-PiPhi-Integration-Token")
    expected = os.environ["PIPHI_INTEGRATION_INTERNAL_TOKEN"].strip()
    if len(tokens) != 1 or not hmac.compare_digest(tokens[0].encode(), expected.encode()):
        raise HTTPException(401, "invalid runtime token")
    if request.headers.getlist("X-Container-Id") != [container]:
        raise HTTPException(403, "invalid runtime scope")
    integration = provisioned_integration()
    for name, value in (("X-PiPhi-Container-Id", container), ("X-Integration-Id", integration),
                        ("X-PiPhi-Integration-Id", integration)):
        if name in request.headers and request.headers.getlist(name) != [value]:
            raise HTTPException(403, "invalid runtime scope")

    # Inspect the original JSON, before model validation collapses aliases.
    if request.method == "POST" and (body := await request.body()):
        try:
            payload = json.loads(body, object_pairs_hook=unique_fields)
        except DuplicateField as exc:
            raise HTTPException(403, "duplicate request fields") from exc
        except (ValueError, RecursionError) as exc:
            raise HTTPException(400, "invalid request body") from exc
        if not matches_scope(payload, container, raw=True):
            raise HTTPException(403, "invalid runtime scope")
