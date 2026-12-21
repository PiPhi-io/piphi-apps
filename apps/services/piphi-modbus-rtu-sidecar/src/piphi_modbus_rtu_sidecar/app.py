from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .lifecycle import lifespan
from .routes import routers
from .security import safe_error_code
from .settings import INTEGRATION_NAME


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_payload(_request: Request, _exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": "Invalid sidecar request"})

    @app.exception_handler(OSError)
    @app.exception_handler(RuntimeError)
    @app.exception_handler(ValueError)
    async def operation_failed(_request: Request, exc: Exception):
        return JSONResponse(status_code=409, content={"detail": safe_error_code(exc)})

    @app.middleware("http")
    async def protect_parent_api(request: Request, call_next):
        # Only liveness is public. State, entities, events, diagnostics,
        # discovery and contract data all reveal operational information.
        if request.scope["path"] != "/health":
            from .authorization import authorize_sidecar_request

            try:
                authorize_sidecar_request(request)
            except HTTPException as exc:
                return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
