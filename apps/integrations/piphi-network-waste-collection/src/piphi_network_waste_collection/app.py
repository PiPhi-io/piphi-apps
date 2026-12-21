from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from .auth import body_matches_scope, container_credentials, matches_scope
from .lifecycle import lifespan
from .native import NATIVE_ROUTES, pull_only
from .routes import routers
from .settings import INTEGRATION_NAME


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        route = (request.method, request.scope["path"])
        if route == ("GET", "/health"):
            return await call_next(request)
        native = pull_only()
        if native:
            owner, expected = "", os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
        else:
            owner, expected = container_credentials() or ("", "")
        if not expected:
            return JSONResponse(
                status_code=503,
                content={"detail": "runtime authentication is not configured"},
            )
        supplied = request.headers.getlist("X-PiPhi-Integration-Token")
        if len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), expected.encode()):
            return JSONResponse(status_code=401, content={"detail": "invalid runtime token"})
        if native:
            if route not in NATIVE_ROUTES:
                return JSONResponse(status_code=404, content={"detail": "route unavailable in native pull-only mode"})
            return await call_next(request)
        if request.headers.getlist("X-Container-Id") != [owner] or not matches_scope(
            request.query_params.multi_items(), owner
        ):
            return JSONResponse(status_code=403, content={"detail": "invalid runtime scope"})
        if request.method == "POST":
            body = await request.body()
            if body and not body_matches_scope(body, owner):
                return JSONResponse(status_code=403, content={"detail": "invalid runtime scope"})
        request.state.container_id = owner
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
