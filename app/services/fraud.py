"""
Fraud rules service.

evaluate_fraud_rules() is called inside the transfer transaction after the
transfer row has been inserted (but before ledger entries and balance updates).

If any rule with action='hold' fires:
  - UPDATE transfers SET status='held'
  - INSERT into risk_flags
  - INSERT into audit_logs
  - Return the list of fired rules so the caller can skip ledger/balance steps.

If only 'flag' rules fire (no hold):
  - INSERT into risk_flags only (transfer proceeds as 'completed')
  - Return the list.

If no rules fire: return empty list.

The caller (execute_transfer) checks the return value:
  - If any rule has action='hold', skip ledger entries and balance updates.
  - Otherwise, proceed normally.
"""

import logging

from sqlalchemy import text

logger = logging.getLogger(__name__)


def evaluate_fraud_rules(
    conn,
    transfer_id: int,
    source_account_id: int,
    amount: int,
) -> list[dict]:
    """
    Run all active fraud rules against the given transfer.

    Args:
        conn:               SQLAlchemy connection (inside the transfer transaction).
        transfer_id:        The ID of the just-inserted transfer row.
        source_account_id:  Source account ID (for velocity checks).
        amount:             Transfer amount in paise.

    Returns:
        A list of dicts, one per fired rule, each with keys:
            id, name, rule_type, action
        Empty list means no rules fired.
    """
    rules = conn.execute(
        text(
            """
            SELECT id, name, rule_type, threshold_amount, threshold_count,
                   window_minutes, action
            FROM risk_rules
            WHERE is_active = true
            ORDER BY id
            """
        )
    ).mappings().all()

    fired: list[dict] = []

    for rule in rules:
        rule_fired = False

        if rule["rule_type"] == "amount_threshold":
            threshold = rule["threshold_amount"]
            if threshold is not None and amount > threshold:
                rule_fired = True

        elif rule["rule_type"] == "velocity":
            count_row = conn.execute(
                text(
                    """
                    SELECT COUNT(*) AS cnt
                    FROM transfers
                    WHERE source_account_id = :src
                      AND created_at > now() - (:window || ' minutes')::interval
                      AND status = 'completed'
                    """
                ),
                {
                    "src": source_account_id,
                    "window": str(rule["window_minutes"] or 60),
                },
            ).fetchone()
            cnt = count_row[0] if count_row else 0
            threshold_count = rule["threshold_count"] or 0
            if cnt >= threshold_count:
                rule_fired = True

        if rule_fired:
            fired.append(dict(rule))

    # Determine whether any fired rule requires a hold
    hold_rules = [r for r in fired if r["action"] == "hold"]

    if hold_rules:
        # Update transfer status to held
        conn.execute(
            text(
                """
                UPDATE transfers
                SET status = 'held', updated_at = now()
                WHERE id = :tid
                """
            ),
            {"tid": transfer_id},
        )

        # Insert into audit_logs
        conn.execute(
            text(
                """
                INSERT INTO audit_logs
                    (transfer_id, changed_by, old_status, new_status)
                VALUES (:tid, 'fraud_system', 'pending', 'held')
                """
            ),
            {"tid": transfer_id},
        )

        # Insert risk_flags for every fired rule (hold or flag)
        for rule in fired:
            conn.execute(
                text(
                    """
                    INSERT INTO risk_flags (transfer_id, rule_id, flagged_at)
                    VALUES (:tid, :rid, now())
                    """
                ),
                {"tid": transfer_id, "rid": rule["id"]},
            )

    elif fired:
        # Only 'flag' rules fired — insert risk_flags, transfer stays 'completed'
        for rule in fired:
            conn.execute(
                text(
                    """
                    INSERT INTO risk_flags (transfer_id, rule_id, flagged_at)
                    VALUES (:tid, :rid, now())
                    """
                ),
                {"tid": transfer_id, "rid": rule["id"]},
            )

    return fired
