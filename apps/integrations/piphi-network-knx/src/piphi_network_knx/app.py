from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from .lifecycle import lifespan
from .routes import routers
from .runtime_auth import authenticate
from .settings import INTEGRATION_NAME


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.scope["path"] not in {"/health", "/ready"}:
            denied = await authenticate(request)
            if denied is not None:
                return denied
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
