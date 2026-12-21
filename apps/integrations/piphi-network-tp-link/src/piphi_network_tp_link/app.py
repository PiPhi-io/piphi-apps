import json
import hmac
import os
import multiprocessing
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiofiles
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from piphi_network_tp_link.contract.command.router import router as command_router
from piphi_network_tp_link.contract.config.routes import config_router
from piphi_network_tp_link.contract.discovery.discovery import router as discovery_router
from piphi_network_tp_link.contract.entities.router import router as entities_router
from piphi_network_tp_link.contract.events.router import router as events_router
from piphi_network_tp_link.contract.health.router import router as health_router
from piphi_network_tp_link.contract.state.router import router as state_router
from piphi_network_tp_link.contract.ui_schema.router import router as ui_schema_router
from piphi_network_tp_link.lib.lifespan import lifespan

app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def require_runtime_auth(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.url.path.rstrip("/") == "/health":
        return await call_next(request)
    expected = os.getenv("PIPHI_INTEGRATION_INTERNAL_TOKEN", "").strip()
    container_id = os.getenv("PIPHI_CONTAINER_ID", "").strip()
    if not expected or (os.getenv("PIPHI_RUNTIME_MODE") == "managed" and not container_id):
        return JSONResponse(
            status_code=503,
            content={"detail": "runtime authentication is not configured"},
        )
    supplied = request.headers.get("X-PiPhi-Integration-Token", "")
    if not hmac.compare_digest(supplied.encode(), expected.encode()) or (
        container_id and request.headers.getlist("X-Container-Id") != [container_id]
    ):
        return JSONResponse(status_code=401, content={"detail": "invalid runtime authentication"})
    return await call_next(request)

app.include_router(health_router)
app.include_router(command_router)
app.include_router(entities_router)
app.include_router(events_router)
app.include_router(discovery_router)
app.include_router(state_router)
app.include_router(ui_schema_router)
app.include_router(config_router)


@app.get("/manifest.json")
async def display_manifest() -> dict:
    path = Path(__file__).parent.parent / "manifest.json"
    async with aiofiles.open(path) as f:
        return json.loads(await f.read())


if __name__ == "__main__":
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
    # Direct module launches historically use 4185; the image defaults to 3666.
    port = int(os.getenv("PORT", "4185"))
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be between 1 and 65535")
    uvicorn.run(
        app, host="127.0.0.1" if managed_host else "0.0.0.0",
        port=port, log_config=config, access_log=False,
    )
