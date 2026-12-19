"""
Reconciliation service.

run_reconciliation() opens its own REPEATABLE READ transaction via the engine
so that the isolation level is set before any statement executes.  It acquires
an advisory row lock (FOR UPDATE NOWAIT) on job_locks, runs 5 accounting
checks, and records the results in reconciliation_runs / reconciliation_issues.

Lock behaviour:
- SELECT ... FOR UPDATE NOWAIT on the job_locks row ensures at most one
  reconciliation run executes at a time.
- If the lock cannot be acquired (another run is in progress) the function
  returns immediately with status='skipped'.

Callers (router, job) do NOT need to pass a connection — run_reconciliation
manages its own connection and transaction lifecycle.  The optional `_conn`
parameter exists only for unit-testing (injecting a connection that already
has the right isolation level set).

All queries are raw SQL via conn.execute(text(...)).
"""

import logging
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.database import engine

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------

def _check_global_balance(conn, run_id: int) -> int:
    """
    Check 1 — global_balance.

    SUM(debits) - SUM(credits) must be 0 across all ledger_entries.
    A non-zero diff means money was created or destroyed.
    """
    row = conn.execute(
        text(
            """
            SELECT
                COALESCE(SUM(CASE WHEN entry_type = 'debit'  THEN amount ELSE 0 END), 0)
              - COALESCE(SUM(CASE WHEN entry_type = 'credit' THEN amount ELSE 0 END), 0)
              AS diff
            FROM ledger_entries
            """
        )
    ).fetchone()

    diff = row[0] if row else 0
    if diff != 0:
        conn.execute(
            text(
                """
                INSERT INTO reconciliation_issues
                    (run_id, check_name, entity_id, expected_value, actual_value)
                VALUES (:run_id, 'global_balance', NULL, '0', :actual)
                """
            ),
            {"run_id": run_id, "actual": str(diff)},
        )
        return 1
    return 0


def _check_transfer_balance(conn, run_id: int) -> int:
    """
    Check 2 — transfer_balance.

    For each transfer, debit amounts minus credit amounts must equal 0.
    """
    rows = conn.execute(
        text(
            """
            SELECT
                transfer_id,
                SUM(CASE WHEN entry_type = 'debit' THEN amount ELSE -amount END) AS net
            FROM ledger_entries
            GROUP BY transfer_id
            HAVING SUM(CASE WHEN entry_type = 'debit' THEN amount ELSE -amount END) != 0
            """
        )
    ).fetchall()

    for row in rows:
        conn.execute(
            text(
                """
                INSERT INTO reconciliation_issues
                    (run_id, check_name, entity_id, expected_value, actual_value)
                VALUES (:run_id, 'transfer_balance', :entity_id, '0', :actual)
                """
            ),
            {"run_id": run_id, "entity_id": row[0], "actual": str(row[1])},
        )
    return len(rows)


def _check_stored_balance(conn, run_id: int) -> int:
    """
    Check 3 — stored_balance.

    The balance column on each account must equal the sum of its ledger entries
    (credits minus debits).
    """
    rows = conn.execute(
        text(
            """
            SELECT
                a.id,
                a.balance AS stored,
                COALESCE(
                    SUM(CASE WHEN le.entry_type = 'credit' THEN le.amount ELSE -le.amount END),
                    0
                ) AS computed
            FROM accounts a
            LEFT JOIN ledger_entries le ON le.account_id = a.id
            GROUP BY a.id, a.balance
            HAVING a.balance != COALESCE(
                SUM(CASE WHEN le.entry_type = 'credit' THEN le.amount ELSE -le.amount END),
                0
            )
            """
        )
    ).fetchall()

    for row in rows:
        account_id, stored, computed = row[0], row[1], row[2]
        conn.execute(
            text(
                """
                INSERT INTO reconciliation_issues
                    (run_id, check_name, entity_id, expected_value, actual_value)
                VALUES (:run_id, 'stored_balance', :entity_id, :expected, :actual)
                """
            ),
            {
                "run_id": run_id,
                "entity_id": account_id,
                "expected": str(computed),
                "actual": str(stored),
            },
        )
    return len(rows)


def _check_overdrafts(conn, run_id: int) -> int:
    """
    Check 4 — overdraft.

    No non-system account should have a negative computed balance.
    """
    rows = conn.execute(
        text(
            """
            SELECT
                a.id,
                COALESCE(
                    SUM(CASE WHEN le.entry_type = 'credit' THEN le.amount ELSE -le.amount END),
                    0
                ) AS computed_balance
            FROM accounts a
            LEFT JOIN ledger_entries le ON le.account_id = a.id
            WHERE a.is_system = false
            GROUP BY a.id
            HAVING COALESCE(
                SUM(CASE WHEN le.entry_type = 'credit' THEN le.amount ELSE -le.amount END),
                0
            ) < 0
            """
        )
    ).fetchall()

    for row in rows:
        account_id, computed_balance = row[0], row[1]
        conn.execute(
            text(
                """
                INSERT INTO reconciliation_issues
                    (run_id, check_name, entity_id, expected_value, actual_value)
                VALUES (:run_id, 'overdraft', :entity_id, '>= 0', :actual)
                """
            ),
            {
                "run_id": run_id,
                "entity_id": account_id,
                "actual": str(computed_balance),
            },
        )
    return len(rows)


def _check_orphans(conn, run_id: int) -> int:
    """
    Check 5 — orphan.

    (a) Transfers with no ledger entries.
    (b) Ledger entries that reference a non-existent transfer.
    """
    issue_count = 0

    # (a) transfers with no ledger entries
    orphan_transfers = conn.execute(
        text(
            """
            SELECT t.id
            FROM transfers t
            LEFT JOIN ledger_entries le ON le.transfer_id = t.id
            WHERE le.id IS NULL
            """
        )
    ).fetchall()

    for row in orphan_transfers:
        conn.execute(
            text(
                """
                INSERT INTO reconciliation_issues
                    (run_id, check_name, entity_id, expected_value, actual_value)
                VALUES (:run_id, 'orphan', :entity_id,
                        'transfer has ledger entries', 'no ledger entries found')
                """
            ),
            {"run_id": run_id, "entity_id": row[0]},
        )
        issue_count += 1

    # (b) ledger entries with no matching transfer
    orphan_entries = conn.execute(
        text(
            """
            SELECT le.id
            FROM ledger_entries le
            LEFT JOIN transfers t ON t.id = le.transfer_id
            WHERE t.id IS NULL
            """
        )
    ).fetchall()

    for row in orphan_entries:
        conn.execute(
            text(
                """
                INSERT INTO reconciliation_issues
                    (run_id, check_name, entity_id, expected_value, actual_value)
                VALUES (:run_id, 'orphan', :entity_id,
                        'ledger entry has matching transfer', 'no transfer found')
                """
            ),
            {"run_id": run_id, "entity_id": row[0]},
        )
        issue_count += 1

    return issue_count


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def run_reconciliation() -> dict:
    """
    Open a REPEATABLE READ connection, acquire the job lock, run all 5 checks,
    and record results.

    Opens and manages its own database connection so that the isolation level
    can be set before any statement executes (required by PostgreSQL).

    Returns:
        dict with keys: run_id (int | None), total_issues (int), status (str)
        status is one of: 'completed', 'skipped', 'failed'
    """
    # Open a raw engine connection with REPEATABLE READ isolation.
    # Setting execution_options before beginning the transaction ensures
    # PostgreSQL sees the right isolation level on the implicit BEGIN.
    with engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    ) as conn:
        # -- Acquire job lock (NOWAIT — skip if another run holds it)
        try:
            conn.execute(
                text(
                    """
                    SELECT * FROM job_locks
                    WHERE job_name = 'reconciliation_job'
                    FOR UPDATE NOWAIT
                    """
                )
            )
        except OperationalError as exc:
            # psycopg2 raises OperationalError (wrapping LockNotAvailable 55P03)
            # when NOWAIT lock acquisition fails.
            conn.rollback()
            logger.info("Reconciliation skipped — lock not available: %s", exc)
            return {"run_id": None, "total_issues": 0, "status": "skipped"}

        # -- Create reconciliation_runs record
        run_row = conn.execute(
            text(
                """
                INSERT INTO reconciliation_runs (started_at, status)
                VALUES (now(), 'running')
                RETURNING id
                """
            )
        ).fetchone()
        run_id = run_row[0]

        total_issues = 0
        try:
            total_issues += _check_global_balance(conn, run_id)
            total_issues += _check_transfer_balance(conn, run_id)
            total_issues += _check_stored_balance(conn, run_id)
            total_issues += _check_overdrafts(conn, run_id)
            total_issues += _check_orphans(conn, run_id)
        except Exception:
            logger.exception("Reconciliation run %d failed during checks", run_id)
            conn.execute(
                text(
                    """
                    UPDATE reconciliation_runs
                    SET ended_at = now(), status = 'failed'
                    WHERE id = :run_id
                    """
                ),
                {"run_id": run_id},
            )
            conn.commit()
            raise

        # -- Mark run complete
        conn.execute(
            text(
                """
                UPDATE reconciliation_runs
                SET ended_at = now(), status = 'completed', total_issues = :n
                WHERE id = :run_id
                """
            ),
            {"n": total_issues, "run_id": run_id},
        )
        conn.commit()

    logger.info(
        "Reconciliation run %d completed — %d issue(s) found", run_id, total_issues
    )
    return {"run_id": run_id, "total_issues": total_issues, "status": "completed"}
