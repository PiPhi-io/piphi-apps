from __future__ import annotations

import os
from typing import Any

from .settings import INTEGRATION_ID


def installed_id() -> str:
    # Core binds an installed UUID; legacy runtimes may only have the package ID.
    return os.getenv("PIPHI_INTEGRATION_ID", INTEGRATION_ID).strip()


def provisioned_auth() -> tuple[str, str]:
    owner = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    token = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    if not installed_id():
        return "", ""
    return owner, token


def matches_scope(payload: dict[str, Any], owner: str) -> bool:
    """Inspect original fields before SDK alias selection or snapshot conversion."""
    installation = installed_id()
    scopes = [payload, payload.get("target"), payload.get("config")]
    if isinstance(payload.get("configs"), list):
        scopes.extend(payload["configs"])
    for scope in scopes:
        if not isinstance(scope, dict):
            continue
        for key in ("container_id", "containerId"):
            if scope.get(key) not in (None, owner):
                return False
        for key in ("integration_id", "integrationId"):
            if scope.get(key) not in (None, installation):
                return False
        for field in ("config", "device", "entity", "container", "integration"):
            snake, camel = f"{field}_id", f"{field}Id"
            if snake in scope and camel in scope and scope[snake] != scope[camel]:
                return False
    return True
