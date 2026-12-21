from __future__ import annotations

import multiprocessing
import hmac
import os
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from .settings import reject_legacy_switches, runtime_port

reject_legacy_switches()

from .lifespan import lifespan
from .oauth import AqaraOAuthClient, AqaraOAuthError, AqaraOAuthSettings, oauth_flows
from .runtime import remove_config, router


app = FastAPI(lifespan=lifespan)

_oauth_transport: httpx.AsyncBaseTransport | None = None


def set_oauth_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _oauth_transport
    _oauth_transport = transport


@app.middleware("http")
async def require_runtime_auth(
    request: Request,
    call_next: Callable[[Request], Awaitable[Response]],
) -> Response:
    if request.url.path in {"/health", "/oauth/callback", "/push/aqara"}:
        return await call_next(request)
    expected = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    if not expected:
        return JSONResponse(status_code=503, content={"detail": "runtime authentication is not configured"})
    supplied = request.headers.get("X-PiPhi-Integration-Token", "")
    if not hmac.compare_digest(supplied, expected):
        return JSONResponse(status_code=401, content={"detail": "invalid runtime token"})
    if os.getenv("PIPHI_RUNTIME_MODE") == "managed":
        owner = os.getenv("PIPHI_CONTAINER_ID", "").strip()
        if any(value != owner for value in request.headers.getlist("X-Container-Id")):
            return JSONResponse(status_code=403, content={"detail": "runtime identity mismatch"})
    return await call_next(request)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, _exc: RequestValidationError) -> JSONResponse:
    # FastAPI includes the invalid input (sometimes the full credential payload).
    return JSONResponse(status_code=422, content={"detail": "Invalid request payload"})


@app.exception_handler(AqaraOAuthError)
async def oauth_error_handler(_request: Request, exc: AqaraOAuthError) -> JSONResponse:
    status = 503 if exc.retryable or exc.category == "provider_credentials_not_configured" else 400
    return JSONResponse(
        status_code=status,
        content={"ok": False, "error_category": exc.category, "retryable": exc.retryable},
    )


@app.post("/oauth/start")
async def oauth_start(payload: dict[str, Any]) -> dict[str, str]:
    settings = AqaraOAuthSettings.from_env()
    return oauth_flows.start(
        settings,
        region=str(payload.get("region") or "us"),
        reauth_config_id=str(payload.get("reauth_config_id") or "").strip() or None,
    )


@app.get("/oauth/callback")
async def oauth_callback(state: str = Query(...), code: str = Query(...)) -> dict[str, Any]:
    flow = oauth_flows.consume_state(state)
    tokens = await AqaraOAuthClient(
        AqaraOAuthSettings.from_env(),
        transport=_oauth_transport,
    ).exchange_code(code, flow)
    return {"ok": True, "oauth_session": oauth_flows.complete(flow, tokens), "next": "/config"}


@app.post("/oauth/revoke")
async def oauth_revoke(payload: dict[str, Any]) -> dict[str, Any]:
    config_id = str(payload.get("config_id") or payload.get("id") or "").strip()
    if not config_id:
        return {"ok": False, "local_credentials_removed": False, "provider_revocation_supported": False}
    removed = await remove_config(config_id)
    return {
        "ok": removed,
        "local_credentials_removed": removed,
        "provider_revocation_supported": False,
        "provider_account_url": "https://home.aqara.com/",
    }


app.include_router(router)


def main() -> None:
    import uvicorn

    config = {
        "version": 1,
        "formatters": {"default": {"format": "%(asctime)s [%(levelname)s] %(message)s"}},
        "handlers": {"default": {"class": "logging.StreamHandler", "formatter": "default"}},
        "root": {"handlers": ["default"], "level": "INFO"},
    }
    multiprocessing.freeze_support()
    managed_host = (
        os.getenv("PIPHI_RUNTIME_MODE") == "managed"
        and os.getenv("PIPHI_RUNTIME_NETWORK_MODE") == "host"
    )
    uvicorn.run(
        app, host="127.0.0.1" if managed_host else "0.0.0.0",
        port=runtime_port(), log_config=config, access_log=False,
    )


if __name__ == "__main__":
    main()
