from __future__ import annotations

from secrets import compare_digest

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .lifecycle import lifespan
from .routes import routers
from .runtime_auth import check_scope, managed_scope, scoped_json
from .settings import INTEGRATION_NAME


async def check_payload_scope(request: Request) -> None:
    for key, value in request.query_params.multi_items():
        check_scope(key, value, request.state.container_id, request.state.installed)
    if request.method != "POST" or not await request.body():
        return
    try:
        scoped_json(await request.body(), request.state.container_id, request.state.installed)
    except (ValueError, RecursionError):
        raise HTTPException(status_code=422, detail="Invalid runtime payload") from None


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan, dependencies=[Depends(check_payload_scope)])

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        if request.url.path == "/health" and request.method == "GET":
            return await call_next(request)
        container, token, installed = managed_scope()
        if not container or not token:
            return JSONResponse({"detail": "Runtime authentication is not configured"}, status_code=503)
        for name, expected in (("X-Container-Id", container), ("X-PiPhi-Integration-Token", token)):
            values = request.headers.getlist(name)
            if len(values) != 1 or not compare_digest(values[0].encode(), expected.encode()):
                return JSONResponse({"detail": "Invalid runtime authentication"}, status_code=401)
        request.state.container_id = container
        request.state.installed = installed
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def invalid_payload(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": "Invalid runtime payload"}, status_code=422)

    for router in routers:
        app.include_router(router)
    return app
