from __future__ import annotations

from fastapi import APIRouter
from piphi_runtime_kit_python import (
    IntegrationDiscoveryRequest,
    build_discovery_response,
)

from ..contract import CONFIG_SCHEMA
from ..discovery import discover_printers

router = APIRouter(tags=["discovery"])


@router.post("/discover")
async def discover(payload: IntegrationDiscoveryRequest | None = None):
    return build_discovery_response(await discover_printers(2.0))


@router.get("/ui-config")
async def ui_config():
    return CONFIG_SCHEMA
