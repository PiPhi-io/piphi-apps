from __future__ import annotations

from fastapi import APIRouter
from piphi_runtime_kit_python import (
    IntegrationDiscoveryRequest,
)

from ..contract import CONFIG_SCHEMA, READINESS

router = APIRouter(tags=["discovery"])


@router.post("/discover")
async def discover(payload: IntegrationDiscoveryRequest | None = None):
    return {"devices": [], **READINESS}


@router.get("/ui-config")
async def ui_config():
    return CONFIG_SCHEMA
