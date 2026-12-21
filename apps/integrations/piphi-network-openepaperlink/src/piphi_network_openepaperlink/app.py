from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .identity import installed_id, matches_scope, provisioned_auth
from .lifecycle import lifespan
from .persistence import SnapshotPersistenceError
from .routes import routers
from .settings import INTEGRATION_NAME
from .state import registry, runtime


async def check_scope(request: Request) -> None:
    if request.method != "POST" or not await request.body():
        return
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(422, "Invalid runtime payload") from None
    if isinstance(body, dict) and not matches_scope(body, request.state.owner):
        raise HTTPException(403, "Runtime identity mismatch")


def create_app() -> FastAPI:
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan, dependencies=[Depends(check_scope)])

    @app.exception_handler(RequestValidationError)
    async def invalid_payload(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": "Invalid runtime payload"})

    @app.exception_handler(SnapshotPersistenceError)
    async def snapshot_failure(request: Request, exc: SnapshotPersistenceError) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": {"snapshot_persistence": exc.status, "published": exc.published}},
        )

    @app.middleware("http")
    async def require_runtime_auth(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path == "/health" and request.method == "GET":
            return await call_next(request)
        owner, expected = provisioned_auth()
        installation = installed_id()
        if (
            not owner or not expected
            or (runtime.auth.container_id and runtime.auth.container_id != owner)
            or (runtime.auth.internal_token and runtime.auth.internal_token != expected)
            or any(entry.get("integration_id") != installation for entry in registry.entries.values())
        ):
            return JSONResponse(
                status_code=503,
                content={"detail": "runtime authentication is not configured"},
            )
        supplied = request.headers.getlist("X-PiPhi-Integration-Token")
        if (
            len(supplied) != 1 or not hmac.compare_digest(supplied[0].encode(), expected.encode())
            or request.headers.getlist("X-Container-Id") != [owner]
        ):
            return JSONResponse(status_code=401, content={"detail": "invalid runtime identity"})
        request.state.owner = owner
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
