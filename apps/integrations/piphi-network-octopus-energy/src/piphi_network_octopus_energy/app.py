from __future__ import annotations

import hmac
import json
import os
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .lifecycle import lifespan
from .routes import routers
from .settings import CONTAINER_ID, INSTALLED_ID, INTEGRATION_NAME, reject_legacy_provider, scope_ready
from .state import runtime


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON member")
    return obj


def create_app() -> FastAPI:
    reject_legacy_provider()
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        try:
            reject_legacy_provider()
        except RuntimeError as exc:
            return JSONResponse(status_code=503, content={"detail": str(exc)})
        if request.scope["path"] == "/health":
            return await call_next(request)
        expected = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "")
        if (not expected or expected != expected.strip() or not scope_ready()
                or runtime.auth.container_id not in ("", CONTAINER_ID)
                or runtime.auth.internal_token not in ("", expected)):
            return JSONResponse(status_code=503, content={"detail": "runtime authentication is not configured"})
        supplied = request.headers.getlist("X-PiPhi-Integration-Token")
        if len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), expected.encode()):
            return JSONResponse(status_code=401, content={"detail": "invalid runtime token"})
        if (request.headers.getlist("X-Container-Id") != [CONTAINER_ID]
                or request.headers.getlist("X-Integration-Id") not in ([], [INSTALLED_ID])):
            return JSONResponse(status_code=403, content={"detail": "invalid runtime scope"})
        if request.method == "POST" and (body := await request.body()):
            try:
                json.loads(body, object_pairs_hook=_unique_object)
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": "invalid JSON body"})
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
