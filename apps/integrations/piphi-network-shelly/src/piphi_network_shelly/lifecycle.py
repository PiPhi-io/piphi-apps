from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .routes.config import restore_config
from .state import runtime, shutdown_runtime


async def startup_sync(_runtime_context, client) -> None:
    try:
        await restore_config(client)
    except Exception:
        # Validation and device exceptions may contain private inputs.
        logging.getLogger(__name__).warning("shelly_startup_restore_failed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    async with runtime_lifespan(runtime, on_startup=startup_sync):
        try:
            yield
        finally:
            await shutdown_runtime()
