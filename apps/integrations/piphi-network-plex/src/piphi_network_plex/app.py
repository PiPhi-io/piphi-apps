from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .lifecycle import lifespan
from .routes import routers
from .runtime_auth import authorize_runtime_request
from .settings import INTEGRATION_NAME


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path == "/health":
            return await call_next(request)
        try:
            await authorize_runtime_request(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, _error: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": "Invalid request"})

    for router in routers:
        app.include_router(router)
    widgets = Path(
        os.getenv("PIPHI_WIDGETS_PATH", str(Path(__file__).resolve().parents[2] / "widgets"))
    )
    if widgets.is_dir():
        app.mount("/widgets", StaticFiles(directory=widgets), name="widgets")
    return app
