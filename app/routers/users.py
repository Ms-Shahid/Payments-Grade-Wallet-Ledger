from fastapi import APIRouter

router = APIRouter()


@router.get("/")
async def users_placeholder():
    return {"status": "ok"}
