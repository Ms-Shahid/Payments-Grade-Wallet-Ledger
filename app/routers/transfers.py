from fastapi import APIRouter

router = APIRouter()


@router.get("/")
async def transfers_placeholder():
    return {"status": "ok"}
