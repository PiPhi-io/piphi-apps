from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from .lifecycle import lifespan
from .routes import routers
from .settings import INTEGRATION_NAME
from .tuya import TuyaClientError


def _tuya_error_status_code(message: str) -> int:
    lowered = message.strip().lower()
    if "already configured" in lowered:
        return 409
    if "timed out" in lowered:
        return 504
    if any(
        token in lowered
        for token in {"requires", "missing", "unsupported command", "disabled", "certified"}
    ):
        return 422
    if "not installed" in lowered or "unavailable" in lowered:
        return 503
    return 502


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Fail closed on every operational route except container health."""
        expected = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
        allow_unauthenticated = (
            os.getenv("PIPHI_ALLOW_UNAUTHENTICATED", "").strip().lower() == "true"
        )
        if request.url.path == "/health":
            return await call_next(request)
        if not expected and not allow_unauthenticated:
            return JSONResponse(
                status_code=503,
                content={"detail": "runtime authentication is not configured"},
            )
        if expected:
            provided = request.headers.get("X-PiPhi-Integration-Token", "")
            if not hmac.compare_digest(provided, expected):
                return JSONResponse(
                    status_code=401, content={"detail": "invalid runtime token"}
                )
        return await call_next(request)

    @app.exception_handler(TuyaClientError)
    async def handle_tuya_client_error(_request: Request, exc: TuyaClientError):
        message = str(exc)
        return JSONResponse(
            status_code=_tuya_error_status_code(message),
            content={
                "ok": False,
                "error": {
                    "type": "tuya_client_error",
                    "message": message,
                },
            },
        )

    for router in routers:
        app.include_router(router)
    return app
