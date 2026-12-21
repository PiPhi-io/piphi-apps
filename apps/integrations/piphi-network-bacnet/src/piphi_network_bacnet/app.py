from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .lifecycle import lifespan
from .routes import routers
from .runtime_auth import authorize, scope
from .settings import INTEGRATION_NAME
from .state import registry


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.scope["path"] == "/health":
            if not scope.owns(registry):
                return JSONResponse(content={"ok": True, "status": "unconfigured"})
        else:
            try:
                await authorize(request)
                if not scope.owns(registry):
                    raise HTTPException(503, "Runtime scope unavailable")
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
