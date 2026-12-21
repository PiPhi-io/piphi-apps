from __future__ import annotations

import os
import secrets

from fastapi import HTTPException, Request
from starlette.routing import get_route_path

_PARENT_ONLY = {
    ("POST", "/v1/mqtt/messages"),
    ("POST", "/v1/mqtt/publish"),
}
_PARENT_OPERATIONS = _PARENT_ONLY | {("GET", "/v1/snapshot"), ("GET", "/v1/devices")}


def authorize_sidecar_request(request: Request) -> None:
    # Match the same path as Starlette, including mounted deployments.
    operation = (request.method, get_route_path(request.scope))
    if operation == ("GET", "/health"):
        return
    parent = os.getenv("PIPHI_ZIGBEE2MQTT_SIDECAR_TOKEN", "").strip()
    internal = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    if secrets.compare_digest(parent.encode(), internal.encode()):
        # Both absent, or one credential ambiguously grants two roles.
        raise HTTPException(status_code=503, detail="Invalid Zigbee2MQTT authentication configuration")
    if len(request.headers.getlist("authorization")) != 1:
        raise HTTPException(status_code=401, detail="Expected one bearer credential")
    authorization = request.headers.get("authorization", "")
    scheme, _, credential = authorization.partition(" ")
    if scheme.lower() == "bearer" and credential:
        if parent and secrets.compare_digest(credential.encode(), parent.encode()):
            if operation not in _PARENT_OPERATIONS:
                raise HTTPException(status_code=403, detail="Outside Zigbee parent scope")
            request.state.zigbee_parent = True
            return
        if internal and secrets.compare_digest(credential.encode(), internal.encode()):
            if operation in _PARENT_ONLY:
                raise HTTPException(status_code=403, detail="Zigbee parent grant required")
            return
    raise HTTPException(status_code=401, detail="Invalid Zigbee2MQTT sidecar authentication")
