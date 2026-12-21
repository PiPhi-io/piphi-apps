from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .lifecycle import lifespan
from .routes import routers
from .runtime_auth import authorize
from .settings import INTEGRATION_NAME
from .state import runtime


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        # Model-level validation errors can include the entire LAN credential payload.
        if request.url.path.rstrip("/") in {"/config", "/config/sync"}:
            return JSONResponse(status_code=422, content={"detail": "Invalid printer configuration"})
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path != "/health" or request.method != "GET":
            denied = await authorize(request, runtime.auth)
            if denied is not None:
                return denied
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    widget_dir = Path(os.getenv("PIPHI_WIDGET_DIR", Path(__file__).resolve().parents[2] / "widgets"))
    if widget_dir.is_dir():
        app.mount("/widgets", StaticFiles(directory=widget_dir), name="bambu-widgets")
    return app
