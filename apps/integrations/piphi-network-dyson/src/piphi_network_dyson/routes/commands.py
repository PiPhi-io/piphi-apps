from fastapi import APIRouter, HTTPException

from ..contract import UNSUPPORTED

router = APIRouter(tags=["commands"])


@router.post("/command")
async def command(payload: dict):
    # Reject before dispatch: a legacy refresh receipt cannot prove device I/O.
    raise HTTPException(status_code=501, detail=UNSUPPORTED)
