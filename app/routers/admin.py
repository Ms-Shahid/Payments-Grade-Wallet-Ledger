"""
Admin endpoints — reconciliation trigger and manual transfer release.

POST /admin/reconciliation/run   — implemented in FEAT-004
POST /admin/transfers/{id}/release — implemented in FEAT-005
"""

from fastapi import APIRouter, Depends, HTTPException, Header
from sqlalchemy import text

from app.database import get_db
from app.dependencies import check_idempotency_header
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
# POST /admin/transfers/{id}/release
# ---------------------------------------------------------------------------

@router.post("/transfers/{transfer_id}/release", status_code=200)
def release_transfer(
    transfer_id: int,
    idempotency_key: str = Depends(check_idempotency_header),
    db=Depends(get_db),
):
    """
    Release a held transfer.

    Executes the deferred ledger entries and balance updates for the held
    transfer, then marks it as 'completed'.  Writes an audit log entry.

    Returns:
        {transfer_id, status}
    """
    # Lock and fetch the transfer
    transfer = db.execute(
        text(
            """
            SELECT id, source_account_id, destination_account_id,
                   amount, status
            FROM transfers
            WHERE id = :tid
            FOR UPDATE
            """
        ),
        {"tid": transfer_id},
    ).mappings().fetchone()

    if transfer is None:
        raise HTTPException(status_code=404, detail="Transfer not found")

    if transfer["status"] != "held":
        raise HTTPException(
            status_code=422,
            detail=f"Transfer is not held (current status: {transfer['status']})",
        )

    source_id = transfer["source_account_id"]
    dest_id = transfer["destination_account_id"]
    amount = transfer["amount"]

    # Lock source and destination accounts in ascending id order
    lock_ids = sorted([source_id, dest_id])
    locked = db.execute(
        text(
            """
            SELECT id, balance, is_system
            FROM accounts
            WHERE id IN (:id1, :id2)
            ORDER BY id
            FOR UPDATE
            """
        ),
        {"id1": lock_ids[0], "id2": lock_ids[1]},
    ).mappings().all()

    locked_by_id = {row["id"]: row for row in locked}
    src = locked_by_id.get(source_id)

    # Re-check balance for non-system source accounts
    if src and not src["is_system"] and src["balance"] < amount:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Insufficient funds for release: "
                f"balance {src['balance']} paise, transfer amount {amount} paise"
            ),
        )

    # Insert ledger entries
    db.execute(
        text(
            """
            INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount)
            VALUES (:tid, :src, 'debit', :amount)
            """
        ),
        {"tid": transfer_id, "src": source_id, "amount": amount},
    )
    db.execute(
        text(
            """
            INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount)
            VALUES (:tid, :dst, 'credit', :amount)
            """
        ),
        {"tid": transfer_id, "dst": dest_id, "amount": amount},
    )

    # Update account balances
    db.execute(
        text(
            """
            UPDATE accounts SET balance = balance - :amount WHERE id = :src
            """
        ),
        {"amount": amount, "src": source_id},
    )
    db.execute(
        text(
            """
            UPDATE accounts SET balance = balance + :amount WHERE id = :dst
            """
        ),
        {"amount": amount, "dst": dest_id},
    )

    # Mark transfer completed
    db.execute(
        text(
            """
            UPDATE transfers
            SET status = 'completed', updated_at = now()
            WHERE id = :tid
            """
        ),
        {"tid": transfer_id},
    )

    # Audit log
    db.execute(
        text(
            """
            INSERT INTO audit_logs
                (transfer_id, changed_by, old_status, new_status)
            VALUES (:tid, 'admin', 'held', 'completed')
            """
        ),
        {"tid": transfer_id},
    )

    db.commit()
    return {"transfer_id": transfer_id, "status": "completed"}
