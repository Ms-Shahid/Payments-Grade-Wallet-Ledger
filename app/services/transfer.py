"""
Transfer execution service.

All money-movement queries are raw SQL via conn.execute(text(...)).
SQLAlchemy ORM is never used here.

Lock ordering rule: always acquire row locks in ascending account id order to
prevent deadlocks when two concurrent transfers involve the same pair of
accounts in opposite directions.

Fraud rules are evaluated after the transfer row is inserted.  If any rule
returns action='hold', the transaction is committed with status='held' and NO
ledger entries or balance updates are written.  Money has not moved.

Admin release (POST /admin/transfers/{id}/release) later executes the deferred
ledger entries and balance updates for a held transfer.
"""

from sqlalchemy import text
from fastapi import HTTPException

from app.services.fraud import evaluate_fraud_rules


def execute_transfer(
    conn,
    source_account_id: int,
    dest_account_id: int,
    amount: int,
    transfer_type: str,
    note: str | None,
    idempotency_key_id: int | None,
) -> dict:
    """
    Execute a double-entry transfer between two accounts.

    For top-up:    source is the cash_in system account, dest is user wallet.
    For withdraw:  source is user wallet, dest is cash_out system account.
    For transfer:  both are user wallet accounts.

    System account balances may go negative (no balance check for them).

    Returns a dict with the created transfer row (status may be 'completed' or
    'held').  Callers must check the returned status.
    """

    # -- STEP 1: lock both account rows in ascending id order to prevent deadlocks
    lock_ids = sorted([source_account_id, dest_account_id])
    locked = conn.execute(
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

    if len(locked) != 2:
        raise HTTPException(status_code=404, detail="One or both accounts not found")

    locked_by_id = {row["id"]: row for row in locked}
    src = locked_by_id.get(source_account_id)
    dst = locked_by_id.get(dest_account_id)

    if src is None or dst is None:
        raise HTTPException(status_code=404, detail="One or both accounts not found")

    # -- STEP 2: re-read balances and reject if source has insufficient funds
    # System accounts (is_system=True) are not balance-checked.
    if not src["is_system"] and src["balance"] < amount:
        raise HTTPException(
            status_code=422,
            detail=f"Insufficient funds: balance {src['balance']} paise, requested {amount} paise",
        )

    # -- STEP 3: INSERT INTO transfers (initial status 'pending')
    transfer_row = conn.execute(
        text(
            """
            INSERT INTO transfers
                (source_account_id, destination_account_id, amount,
                 transfer_type, status, note, idempotency_key_id)
            VALUES
                (:src, :dst, :amount, :ttype, 'pending', :note, :key_id)
            RETURNING id, source_account_id, destination_account_id,
                      amount, transfer_type, status, note,
                      idempotency_key_id, created_at, updated_at
            """
        ),
        {
            "src": source_account_id,
            "dst": dest_account_id,
            "amount": amount,
            "ttype": transfer_type,
            "note": note,
            "key_id": idempotency_key_id,
        },
    ).mappings().one()

    transfer_id = transfer_row["id"]

    # -- STEP 3b: evaluate fraud rules (after transfer insert, before ledger entries)
    # Skip fraud checks for system-sourced transfers (top-ups come from cash_in
    # system account and are not user-initiated transfers that need fraud review).
    if src["is_system"]:
        fired_rules = []
    else:
        fired_rules = evaluate_fraud_rules(
            conn=conn,
            transfer_id=transfer_id,
            source_account_id=source_account_id,
            amount=amount,
        )

    hold_rules = [r for r in fired_rules if r["action"] == "hold"]

    if hold_rules:
        # Transfer is held — no ledger entries, no balance updates.
        # The fraud service already set status='held' and wrote audit_logs /
        # risk_flags.  Re-read the updated row to return the correct status.
        updated_row = conn.execute(
            text(
                """
                SELECT id, source_account_id, destination_account_id,
                       amount, transfer_type, status, note,
                       idempotency_key_id, created_at, updated_at
                FROM transfers
                WHERE id = :tid
                """
            ),
            {"tid": transfer_id},
        ).mappings().one()
        return dict(updated_row)

    # -- STEP 4: INSERT two ledger_entries (debit on source, credit on destination)
    conn.execute(
        text(
            """
            INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount)
            VALUES (:tid, :src, 'debit', :amount)
            """
        ),
        {"tid": transfer_id, "src": source_account_id, "amount": amount},
    )
    conn.execute(
        text(
            """
            INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount)
            VALUES (:tid, :dst, 'credit', :amount)
            """
        ),
        {"tid": transfer_id, "dst": dest_account_id, "amount": amount},
    )

    # Assert double-entry balance: total debits == total credits for this transfer
    balance_check = conn.execute(
        text(
            """
            SELECT
                COALESCE(SUM(CASE WHEN entry_type = 'debit'  THEN amount ELSE 0 END), 0) AS total_debit,
                COALESCE(SUM(CASE WHEN entry_type = 'credit' THEN amount ELSE 0 END), 0) AS total_credit
            FROM ledger_entries
            WHERE transfer_id = :tid
            """
        ),
        {"tid": transfer_id},
    ).mappings().one()

    assert balance_check["total_debit"] == balance_check["total_credit"], (
        f"Ledger imbalance on transfer {transfer_id}: "
        f"debit={balance_check['total_debit']}, credit={balance_check['total_credit']}"
    )

    # -- STEP 5: UPDATE account balances
    conn.execute(
        text(
            """
            UPDATE accounts
            SET balance = balance - :amount
            WHERE id = :source
            """
        ),
        {"amount": amount, "source": source_account_id},
    )
    conn.execute(
        text(
            """
            UPDATE accounts
            SET balance = balance + :amount
            WHERE id = :dest
            """
        ),
        {"amount": amount, "dest": dest_account_id},
    )

    # -- STEP 6: Mark transfer completed
    completed_row = conn.execute(
        text(
            """
            UPDATE transfers
            SET status = 'completed', updated_at = now()
            WHERE id = :tid
            RETURNING id, source_account_id, destination_account_id,
                      amount, transfer_type, status, note,
                      idempotency_key_id, created_at, updated_at
            """
        ),
        {"tid": transfer_id},
    ).mappings().one()

    return dict(completed_row)
