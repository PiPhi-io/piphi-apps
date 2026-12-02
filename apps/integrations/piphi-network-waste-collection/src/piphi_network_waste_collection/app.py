from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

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
        if request.url.path == "/health":
            return await call_next(request)
        expected = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
        development_bypass = (
            not pull_only()
            and os.getenv("PIPHI_ENV", "").lower() == "development"
            and os.getenv("PIPHI_ALLOW_UNAUTHENTICATED", "").lower() == "true"
        )
        if not expected and not development_bypass:
            return JSONResponse(
                status_code=503,
                content={"detail": "runtime authentication is not configured"},
            )
        supplied = request.headers.get("X-PiPhi-Integration-Token", "")
        if expected and not hmac.compare_digest(supplied, expected):
            return JSONResponse(status_code=401, content={"detail": "invalid runtime token"})
        if pull_only() and (request.method, request.url.path) not in NATIVE_ROUTES:
            return JSONResponse(status_code=404, content={"detail": "route unavailable in native pull-only mode"})
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
