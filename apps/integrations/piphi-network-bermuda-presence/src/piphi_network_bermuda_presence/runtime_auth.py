from __future__ import annotations

import os
import secrets

from fastapi import HTTPException, Request


def provisioned_identity() -> tuple[str, str] | None:
    container = os.getenv("PIPHI_CONTAINER_ID", "")
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "")
    if all(v and v.isascii() and v.isprintable() and " " not in v and "," not in v for v in (container, token)):
        return container, token
    return None


def _matches(value: object, expected: str) -> bool:
    return isinstance(value, str) and value.isascii() and secrets.compare_digest(value, expected)


def validate_scope(payload: dict, identity: tuple[str, str]) -> None:
    container, token = identity
    for key in ("container_id", "containerId"):
        if key in payload and payload[key] != container:
            raise HTTPException(401, "invalid runtime container scope")
    for key in ("internal_token", "internalToken"):
        if key in payload and not _matches(payload[key], token):
            raise HTTPException(401, "invalid runtime authentication")


async def authorize_runtime_request(request: Request) -> None:
    identity = provisioned_identity()
    if not identity:
        raise HTTPException(status_code=503, detail="runtime authentication is not configured")
    container, token = identity
    tokens = request.headers.getlist("X-PiPhi-Integration-Token")
    auth = request.headers.getlist("Authorization")
    if (
        request.headers.getlist("X-Container-Id") != [container]
        or "X-PiPhi-Container-Id" in request.headers
        or len(tokens) != 1 or not _matches(tokens[0], token)
        or (auth and (len(auth) != 1 or not _matches(auth[0], f"Bearer {token}")))
    ):
        raise HTTPException(401, "invalid runtime authentication")
    # Check both aliases before Pydantic chooses one and discards the other.
    if request.method == "POST" and await request.body():
        try:
            payload = await request.json()
        except ValueError:
            raise HTTPException(422, "invalid request") from None
        if isinstance(payload, dict):
            validate_scope(payload, identity)
            target = payload.get("target")
            if isinstance(target, dict):
                validate_scope(target, identity)
            configs = payload.get("configs")
            if isinstance(configs, list):
                for config in configs:
                    if isinstance(config, dict):
                        validate_scope(config, identity)
