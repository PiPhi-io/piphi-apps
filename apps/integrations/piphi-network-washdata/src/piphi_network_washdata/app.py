from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .lifecycle import lifespan
from .routes import routers
from .runtime_auth import authenticate, provisioned
from .settings import INTEGRATION_NAME
from .state import require_owner


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request, _exc):
        return JSONResponse(status_code=422, content={"detail": "Invalid request"})

    @app.middleware("http")
    async def authorize(request: Request, call_next):
        if (
            request.scope["path"] == "/health"
            and request.method == "GET"
            and "X-PiPhi-Integration-Token" not in request.headers
        ):
            return JSONResponse({"ok": True, "status": "alive"})
        try:
            owner = provisioned()
            await authenticate(request, owner)
            require_owner(owner)
            response = await call_next(request)
            require_owner(owner)
            return response
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    for router in routers:
        app.include_router(router)
    return app
