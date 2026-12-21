from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from .auth import check_config_json, identity, managed, pin_auth
from .lifecycle import lifespan
from .persistence import StorageUnavailable
from .routes import routers
from .settings import INTEGRATION_NAME
from .state import runtime


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.exception_handler(StorageUnavailable)
    async def storage_unavailable(request: Request, exc: StorageUnavailable) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": "storage_unavailable"})

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path == "/health":
            return await call_next(request)
        scope, expected = identity()
        if not expected or (managed() and not scope):
            return JSONResponse(
                status_code=503, content={"detail": "runtime authentication is not configured"}
            )
        supplied = request.headers.getlist("X-PiPhi-Integration-Token")
        if (
            request.headers.getlist("X-Container-Id") != ([scope] if scope else [])
            or len(supplied) != 1
            or not hmac.compare_digest(supplied[0].encode(), expected.encode())
        ):
            return JSONResponse(status_code=401, content={"detail": "invalid runtime authentication"})
        if request.method == "POST" and request.url.path in {"/config", "/config/sync", "/deconfigure"}:
            try:
                check_config_json(await request.body(), scope, expected)
            except (ValueError, RecursionError):
                return JSONResponse(status_code=400, content={"detail": "invalid configuration scope"})
        pin_auth(runtime)
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
