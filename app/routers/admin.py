from fastapi import APIRouter

router = APIRouter()


@router.get("/")
async def admin_placeholder():
    return {"status": "ok"}
