from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .lifecycle import lifespan
from .routes import routers
from .runtime_auth import authorize_runtime_request
from .settings import INTEGRATION_NAME
from .state import TargetConflict


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.exception_handler(TargetConflict)
    async def target_conflict(_request: Request, exc: TargetConflict):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.middleware("http")
    async def protect_runtime_api(request: Request, call_next):
        if request.scope["path"] != "/health":
            try:
                await authorize_runtime_request(request)
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code, content={"detail": exc.detail}
                )
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
