from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .gateway import GatewayError
from .lifecycle import lifespan
from .routes import routers
from .runtime_auth import authorize_runtime_request
from .settings import INTEGRATION_NAME


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def protect_runtime_api(request: Request, call_next):
        if request.url.path == "/health":
            return await call_next(request)
        try:
            await authorize_runtime_request(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _exc):
        return JSONResponse(status_code=422, content={"detail": "invalid request"})

    @app.exception_handler(GatewayError)
    async def gateway_failure(_request, _exc):
        return JSONResponse(status_code=502, content={"detail": "BLE gateway unavailable"})

    for router in routers:
        app.include_router(router)
    return app
