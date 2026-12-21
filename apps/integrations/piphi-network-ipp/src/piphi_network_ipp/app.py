from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from .lifecycle import lifespan
from .routes import routers
from .runtime_auth import authorize
from .settings import INTEGRATION_NAME
from .state import runtime


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def invalid_payload(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "Invalid runtime payload"}, status_code=422)

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        if request.url.path != "/health" or request.method != "GET":
            denied = await authorize(request, runtime.auth)
            if denied is not None:
                return denied
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
