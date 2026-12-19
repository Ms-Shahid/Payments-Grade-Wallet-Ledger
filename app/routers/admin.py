"""
Admin endpoints — reconciliation trigger and manual transfer release.

POST /admin/reconciliation/run  — implemented in FEAT-004
POST /admin/transfers/{id}/release — stub (FEAT-005)
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text

from app.database import get_db
from app.services.reconciliation import run_reconciliation

router = APIRouter()


# ---------------------------------------------------------------------------
# POST /admin/reconciliation/run
# ---------------------------------------------------------------------------

@router.post("/reconciliation/run", status_code=200)
def trigger_reconciliation():
    """
    Synchronously run a full reconciliation pass in a REPEATABLE READ
    transaction and return the summary.

    run_reconciliation manages its own DB connection; no session dependency
    is needed here.

    Returns:
        {run_id, total_issues, status}
    """
    result = run_reconciliation()
    return result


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
        raise HTTPException(status_code=404, detail="Transfer not found")
    return {
        "transfer_id": row[0],
        "status": row[1],
        "message": "Release stub — not yet implemented",
    }
