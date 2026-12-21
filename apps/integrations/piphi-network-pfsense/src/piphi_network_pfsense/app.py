from __future__ import annotations

import hmac
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .lifecycle import lifespan
from .routes import routers
from .settings import INTEGRATION_NAME


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path == "/health":
            return await call_next(request)
        expected = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
        if not expected:
            return JSONResponse(
                status_code=503,
                content={"detail": "runtime authentication is not configured"},
            )
        tokens = request.headers.getlist("X-PiPhi-Integration-Token")
        if (
            len(tokens) != 1
            or "," in tokens[0]
            or "authorization" in request.headers
            or not hmac.compare_digest(tokens[0].encode(), expected.encode())
        ):
            return JSONResponse(
                status_code=401,
                content={"detail": "invalid runtime token"},
            )
        for header in ("X-Container-Id", "X-PiPhi-Idempotency-Key"):
            values = request.headers.getlist(header)
            if len(values) > 1 or (values and "," in values[0]):
                return JSONResponse(
                    status_code=400,
                    content={"detail": f"ambiguous {header}"},
                )
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    widget_dir = Path(
        os.getenv("PIPHI_WIDGET_DIR", Path(__file__).resolve().parents[2] / "widgets")
    )
    if widget_dir.is_dir():
        app.mount("/widgets", StaticFiles(directory=widget_dir), name="pfsense-widgets")
    return app
