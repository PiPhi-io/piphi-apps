from __future__ import annotations

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from .authorization import authorize_sidecar_request
from .lifecycle import lifespan
from .routes import routers
from .security import install_log_scrubbing
from .settings import INTEGRATION_NAME, InvalidTransport, validate_transport


def create_app() -> FastAPI:
    validate_transport()
    install_log_scrubbing()
    app = FastAPI(title=INTEGRATION_NAME, lifespan=lifespan)

    @app.middleware("http")
    async def protect_sidecar_api(request: Request, call_next):
        try:
            validate_transport()
            authorize_sidecar_request(request)
        except InvalidTransport as exc:
            return JSONResponse(status_code=503, content={"detail": str(exc)})
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
        return await call_next(request)

    for router in routers:
        app.include_router(router)
    return app
