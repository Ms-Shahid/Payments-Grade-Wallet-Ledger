from fastapi import APIRouter

router = APIRouter()


@router.get("/")
async def wallets_placeholder():
    return {"status": "ok"}
