from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .lifecycle import lifespan
from .routes import routers
from .settings import INTEGRATION_NAME
from .runtime_auth import authorize_runtime_request
from .state import runtime


def create_app() -> FastAPI:
    app = FastAPI(
        title=INTEGRATION_NAME,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def runtime_auth_boundary(request: Request, call_next):
        if request.url.path in {"/health", "/oauth/callback"}:
            return await call_next(request)
        allow_bootstrap = request.url.path in {
            "/config", "/config/sync", "/oauth/start", "/ui-config", "/discover", "/contract",
        }
        try:
            authorize_runtime_request(request, runtime_context=runtime, allow_bootstrap=allow_bootstrap)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
