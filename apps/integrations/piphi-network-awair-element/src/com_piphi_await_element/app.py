import os
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from com_piphi_await_element.contract.command.router import router as command_router
from com_piphi_await_element.contract.config.routes import config_router
from com_piphi_await_element.contract.discovery.discovery import discovery_router
from com_piphi_await_element.contract.entities.router import router as entities_router
from com_piphi_await_element.contract.events.router import router as events_router
from com_piphi_await_element.contract.health.router import router as health_router
from com_piphi_await_element.contract.state.router import router as state_router
from com_piphi_await_element.contract.ui_schema.router import router as ui_schema
from com_piphi_await_element.lib.lifespan import lifespan
from com_piphi_await_element.lib.logging import configure_logging
from com_piphi_await_element.lib.manifest import load_manifest
from com_piphi_await_element.lib.scope import authenticate

configure_logging()

app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def require_runtime_auth(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    if request.scope["path"] != "/health":
        try:
            await authenticate(request)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    return await call_next(request)

app.include_router(health_router)
app.include_router(command_router)
app.include_router(entities_router)
if os.getenv("PIPHI_AWAIR_NATIVE_PULL_ONLY") != "true":
    app.include_router(events_router)
app.include_router(discovery_router)
app.include_router(state_router)

app.include_router(router=ui_schema)

app.include_router(router=config_router)

@app.get("/manifest.json")
async def display_manifest():
    return load_manifest()


def container_address() -> tuple[str, int]:
    managed_host = (
        os.getenv("PIPHI_RUNTIME_MODE") == "managed"
        and os.getenv("PIPHI_RUNTIME_NETWORK_MODE") == "host"
    )
    port = int(os.getenv("PORT", "3665"))
    if not 1 <= port <= 65535:
        raise ValueError("PORT must be an integer between 1 and 65535")
    if managed_host:
        return "127.0.0.1", port
    # Docker bridge forwarding and manual launches require the existing wildcard bind.
    return "0.0.0.0", port  # nosec B104


if __name__ == "__main__":
    import uvicorn

    host, port = container_address()
    uvicorn.run(app, host=host, port=port)
