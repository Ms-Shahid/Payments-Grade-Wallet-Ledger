"""
Admin endpoints — reconciliation and manual transfer release.

Both endpoints are stubs; full logic is implemented in FEAT-004 and FEAT-005.
"""

from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.database import get_db

router = APIRouter()


# ---------------------------------------------------------------------------
# POST /admin/reconciliation/run  (stub — full logic in FEAT-004)
# ---------------------------------------------------------------------------

@router.post("/reconciliation/run", status_code=202)
def run_reconciliation(db=Depends(get_db)):
    """
    Trigger a reconciliation run.
    Full implementation in FEAT-004; this stub acknowledges the request.
    """
    return {"status": "accepted", "message": "Reconciliation run enqueued (stub)"}


# ---------------------------------------------------------------------------
# POST /admin/transfers/{id}/release  (stub — full logic in FEAT-005)
# ---------------------------------------------------------------------------

@router.post("/transfers/{transfer_id}/release", status_code=200)
def release_transfer(transfer_id: int, db=Depends(get_db)):
    """
    Manually release a held transfer.
    Full implementation in FEAT-005; this stub returns the transfer status.
    """
    row = db.execute(
        text("SELECT id, status FROM transfers WHERE id = :tid"),
        {"tid": transfer_id},
    ).fetchone()
    if row is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Transfer not found")
    return {"transfer_id": row[0], "status": row[1], "message": "Release stub — not yet implemented"}
