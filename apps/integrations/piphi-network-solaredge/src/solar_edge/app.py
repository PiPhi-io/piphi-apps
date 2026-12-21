from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .lifecycle import lifespan
from .routes import routers
from .settings import INTEGRATION_NAME
from .runtime_auth import authorize_runtime_request
from .solaredge_client import SolarEdgeAuthenticationError


def _omit_query_access(record: logging.LogRecord) -> bool:
    return "?" not in record.getMessage()


def create_app() -> FastAPI:
    # Windows native imports the ASGI app directly and supplies its own Uvicorn
    # logging configuration. Filter before handlers can format query strings.
    logging.getLogger("uvicorn.access").addFilter(_omit_query_access)
    app = FastAPI(
        title=INTEGRATION_NAME,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.exception_handler(SolarEdgeAuthenticationError)
    async def reauthorization_required(_request: Request, _exc: SolarEdgeAuthenticationError):
        return JSONResponse(status_code=409, content={"detail": {"error": "reauthorization_required", "reauth_required": True}})

    @app.middleware("http")
    async def runtime_auth_boundary(request: Request, call_next):
        if request.url.path in {"/health", "/oauth/callback"}:
            return await call_next(request)
        try:
            await authorize_runtime_request(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
