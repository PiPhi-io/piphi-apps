from fastapi import APIRouter, HTTPException

router = APIRouter(tags=["commands"])


@router.post("/command")
async def command() -> None:
    raise HTTPException(status_code=405, detail="This integration is strictly read-only; commands are not supported")
