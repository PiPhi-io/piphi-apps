from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles

from .lifespan import lifespan
from .runtime import router
from .runtime_auth import authenticate


def create_app() -> FastAPI:
    application = FastAPI(title="PiPhi Network Steam", lifespan=lifespan)

    @application.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.scope["path"] != "/health":
            denied = await authenticate(request)
            if denied is not None:
                return denied
        return await call_next(request)

    widget_dir = Path(os.getenv("PIPHI_WIDGET_DIR", Path.cwd() / "widgets"))
    if widget_dir.is_dir():
        application.mount("/widgets", StaticFiles(directory=widget_dir), name="steam-widgets")
    application.include_router(router)
    return application


app = create_app()
