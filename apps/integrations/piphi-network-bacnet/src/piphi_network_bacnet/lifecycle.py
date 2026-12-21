from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from piphi_runtime_kit_python import runtime_lifespan

from .runtime_auth import managed_auth
from .state import reset_runtime_state, runtime


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await reset_runtime_state()
    managed_auth()
    try:
        async with runtime_lifespan(runtime, background_task_grace_period_seconds=0):
            yield
    finally:
        await reset_runtime_state()
