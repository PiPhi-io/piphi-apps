from fastapi import APIRouter

from ..contract import CAPABILITIES, COMMANDS

router = APIRouter(tags=["entities"])


@router.get("/entities")
async def entities():
    return {"entities": [], "capabilities": CAPABILITIES, "commands": COMMANDS}
