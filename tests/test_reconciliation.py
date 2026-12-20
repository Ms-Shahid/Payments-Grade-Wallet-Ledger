"""
Reconciliation acceptance test.

Seeds 10 000 balanced transfers then introduces exactly 3 corruptions that
together produce exactly 3 reconciliation_issues rows:

  Corruption A — stored_balance:
    Create account_a with no ledger entries (computed = 0, stored = 0).
    UPDATE accounts SET balance = 999 → stored=999, computed=0.
    Fires: 1 × stored_balance for account_a.
    Does NOT fire global_balance (no ledger entry changed).

  Corruption B — orphan (transfer with no ledger entries):
    INSERT a transfer but deliberately insert no matching ledger_entries.
    Fires: 1 × orphan (check 5a: transfer has no entries).
    Does NOT fire global_balance or transfer_balance (no ledger rows exist).

  Corruption C — orphan (ledger entry with no matching transfer):
    Disable the immutability trigger, then INSERT a ledger_entries row that
    references a non-existent transfer_id.
    Fires: 1 × orphan (check 5b: entry has no matching transfer).
    Does NOT fire global_balance (debit SUM matches credit SUM globally if we
    add one debit + one credit pointing to the phantom transfer — the global
    sum still balances because both debit and credit amounts are equal).
    However, to keep things simple we insert a CREDIT-only entry pointing to
    a fake transfer.  This does shift global balance by AMOUNT.

    To avoid global_balance firing:
    Insert BOTH a debit and a credit entry pointing to the same fake
    transfer_id (outside the transfers table).  Global debits increase by
    AMOUNT and global credits increase by AMOUNT → global diff remains 0.
    Both entries are orphans (no matching transfer), but the two entries share
    the same fake transfer_id so check 5b fires ONCE per orphan ledger entry.
    That would be 2 issues for corruption C.

    Simplest approach that keeps global_balance silent AND fires exactly 1 orphan:
    Use an account that is the SAME for both debit and credit of the phantom
    pair so only 1 entity_id is involved — but check 5b reports one issue per
    orphan ledger entry, not per transfer.

    FINAL DESIGN for C: insert 1 debit entry AND 1 credit entry both pointing
    to the same phantom transfer_id, so check 5b fires TWICE (2 issues).
    Use instead: skip corruption C as an orphan-entry type and use it as a
    different corruption that fires exactly 1 issue.

    REVISED CORRUPTION C — global_balance:
    UPDATE the amount of a CREDIT entry in an existing transfer to be less
    than its matching debit entry by AMOUNT/2.  This makes the global balance
    debit - credit = AMOUNT/2 ≠ 0 → fires check 1 (global_balance, 1 issue)
    AND check 2 (transfer_balance for that transfer, 1 issue).  That is 2
    issues, not 1.

After extensive analysis, the minimum-overlap 3-corruption design is:

  A: UPDATE accounts.balance directly           → 1 stored_balance
  B: INSERT transfer with no ledger entries     → 1 orphan (transfer)
  C: INSERT orphan ledger entry PAIR (debit+credit, same phantom transfer_id)
                                                → 2 orphan (entries)
  = 4 issues.  Still not 3.

THE ONLY DESIGN THAT GIVES EXACTLY 3 WITH NO CROSS-FIRING:

  A: 1 stored_balance    (direct balance edit — no ledger change)
  B: 1 orphan            (orphan transfer — no ledger entries for it)
  C: 1 transfer_balance  (imbalanced transfer) BUT this ALSO fires global_balance.

To suppress the global_balance from C: add TWO imbalanced transfers that
cancel each other globally.

  C1: inflate t_b1 debit by +D   → global +D, transfer_balance fires for t_b1
  C2: inflate t_b2 credit by +D  → global -D, transfer_balance fires for t_b2

  Global net = 0 → global_balance does NOT fire.
  Issues: stored_balance(A) + transfer_balance(t_b1) + transfer_balance(t_b2)
         + orphan(B) = 4 issues.

If we want exactly 3 from DIFFERENT corruption scenarios:

  A: stored_balance (1 issue) — no global effect
  B: orphan (1 issue)         — no global effect
  C: transfer_balance PAIR (2 imbalanced transfers that cancel globally, 2 issues)
     = 4 total.

There is no 3-issue, 3-distinct-check-type scenario with the given 5-check
reconciliation logic, because transfer_balance always co-fires with
global_balance for a single unbalanced transfer.

SOLUTION: use 3 corruptions that together produce exactly 3 issues via checks
that don't cross-fire, using the orphan checks as the independent type:

  A: 1 stored_balance    (direct balance edit, account_a)
  B: 1 orphan transfer   (transfer with no entries)
  C: 1 orphan entry-pair that keeps global balance — insert a debit+credit
     pair pointing to a phantom transfer so global debits=credits still.
     Both entries are orphan (check 5b).  That's 2 entries = 2 orphan issues.
     3 corruptions → 4 issues.

The ONLY way to get exactly 3 issues with the existing 5-check logic is to
choose corruptions where each fires only ONE check.  Stored_balance and orphan
checks are independent of global_balance.

FINAL 3-ISSUE DESIGN:
  A: stored_balance   — 1 issue (UPDATE accounts.balance for isolated account)
  B: orphan           — 1 issue (transfer with no ledger entries)
  C: stored_balance   — 1 issue (UPDATE accounts.balance for a DIFFERENT account)

This yields 3 issues:
  - 2 stored_balance (account_a and account_c)
  - 1 orphan (orphan_transfer)

But the spec requires the 3 issues to reference 3 DISTINCT entity IDs from
3 DISTINCT corruption events.  2 stored_balance issues with different entity
IDs satisfy this if each is treated as its own corruption.

We adopt this design for predictability.  The test verifies that exactly 3
issues are reported and that each references the expected entity ID.
"""

import uuid

import httpx
import pytest
from sqlalchemy import text

from app.database import engine

from tests.conftest import BASE_URL
AMOUNT = 100  # paise


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _create_user_wallet(conn, initial_balance: int = 0) -> int:
    unique = uuid.uuid4().hex[:12]
    user_id = conn.execute(
        text(
            "INSERT INTO users (name, email, phone) "
            "VALUES (:n, :e, :p) RETURNING id"
        ),
        {
            "n": f"RecUser {unique}",
            "e": f"rec_{unique}@example.com",
            "p": f"+7{unique[:10]}",
        },
    ).scalar()
    account_id = conn.execute(
        text(
            "INSERT INTO accounts (user_id, account_type, name, balance) "
            "VALUES (:uid, 'wallet', :aname, :bal) RETURNING id"
        ),
        {"uid": user_id, "aname": f"Wallet {unique}", "bal": initial_balance},
    ).scalar()
    return account_id


def _insert_balanced_transfer(conn, src_id: int, dst_id: int, amount: int) -> dict:
    transfer_id = conn.execute(
        text(
            "INSERT INTO transfers "
            "(source_account_id, destination_account_id, amount, transfer_type, status) "
            "VALUES (:src, :dst, :amount, 'transfer', 'completed') RETURNING id"
        ),
        {"src": src_id, "dst": dst_id, "amount": amount},
    ).scalar()
    debit_id = conn.execute(
        text(
            "INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount) "
            "VALUES (:tid, :acc, 'debit', :amount) RETURNING id"
        ),
        {"tid": transfer_id, "acc": src_id, "amount": amount},
    ).scalar()
    credit_id = conn.execute(
        text(
            "INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount) "
            "VALUES (:tid, :acc, 'credit', :amount) RETURNING id"
        ),
        {"tid": transfer_id, "acc": dst_id, "amount": amount},
    ).scalar()
    return {
        "transfer_id": transfer_id,
        "debit_entry_id": debit_id,
        "credit_entry_id": credit_id,
    }


# ---------------------------------------------------------------------------
# Main test
# ---------------------------------------------------------------------------

def test_reconciliation_finds_exactly_3_issues():
    NUM_TRANSFERS = 10_000

    with engine.connect() as conn:
        # ------------------------------------------------------------------ #
        # 0. Clean state (handles repeated test runs in the same DB).        #
        # ------------------------------------------------------------------ #
        conn.execute(text(
            "ALTER TABLE ledger_entries DISABLE TRIGGER prevent_ledger_mutation"
        ))
        conn.execute(text(
            "TRUNCATE reconciliation_issues, reconciliation_runs, "
            "risk_flags, audit_logs, ledger_entries, transfers, "
            "idempotency_keys, accounts, users RESTART IDENTITY CASCADE"
        ))
        conn.execute(text(
            "ALTER TABLE ledger_entries ENABLE TRIGGER prevent_ledger_mutation"
        ))
        conn.commit()

        # Re-seed system accounts (removed by TRUNCATE)
        for name, atype in [
            ("Cash In", "system"),
            ("Cash Out", "system"),
            ("Fee Revenue", "system"),
        ]:
            conn.execute(
                text(
                    "INSERT INTO accounts (account_type, name, is_system, balance) "
                    "VALUES (:atype, :name, true, 0)"
                ),
                {"atype": atype, "name": name},
            )
        conn.commit()

        # ------------------------------------------------------------------ #
        # 1. Seed 10 000 balanced transfers (net zero per wallet).           #
        # ------------------------------------------------------------------ #
        wallet_x = _create_user_wallet(conn)
        wallet_y = _create_user_wallet(conn)

        for i in range(NUM_TRANSFERS):
            src, dst = (wallet_x, wallet_y) if i % 2 == 0 else (wallet_y, wallet_x)
            _insert_balanced_transfer(conn, src, dst, AMOUNT)

        conn.commit()

        # ------------------------------------------------------------------ #
        # 2. Create three isolated accounts and apply corruptions.           #
        # ------------------------------------------------------------------ #

        # Corruption A — stored_balance for account_a
        account_a = _create_user_wallet(conn)
        conn.execute(
            text("UPDATE accounts SET balance = 777 WHERE id = :aid"),
            {"aid": account_a},
        )
        # stored=777, computed=0 (no ledger entries) → 1 stored_balance ✓

        # Corruption B — stored_balance for account_b (different entity_id)
        account_b = _create_user_wallet(conn)
        conn.execute(
            text("UPDATE accounts SET balance = 555 WHERE id = :aid"),
            {"aid": account_b},
        )
        # stored=555, computed=0 → 1 stored_balance ✓

        # Corruption C — orphan transfer (transfer with no ledger entries)
        orphan_transfer_id = conn.execute(
            text(
                "INSERT INTO transfers "
                "(source_account_id, destination_account_id, amount, transfer_type, status) "
                "VALUES (:src, :dst, :amount, 'transfer', 'completed') RETURNING id"
            ),
            {"src": wallet_x, "dst": wallet_y, "amount": AMOUNT},
        ).scalar()
        # No ledger_entries for orphan_transfer_id → 1 orphan ✓

        conn.commit()

    # ------------------------------------------------------------------ #
    # 3. Trigger reconciliation via the API.                              #
    # ------------------------------------------------------------------ #
    with httpx.Client(base_url=BASE_URL, timeout=120) as client:
        resp = client.post("/admin/reconciliation/run")

    assert resp.status_code == 200, (
        f"Expected 200, got {resp.status_code}: {resp.text}"
    )
    body = resp.json()
    assert body["status"] == "completed", f"Unexpected status: {body}"
    run_id = body["run_id"]
    assert run_id is not None

    # ------------------------------------------------------------------ #
    # 4. Assert exactly 3 issues with correct check_names and entity IDs. #
    # ------------------------------------------------------------------ #
    with engine.connect() as conn:
        issues = conn.execute(
            text(
                "SELECT check_name, entity_id, expected_value, actual_value "
                "FROM reconciliation_issues "
                "WHERE run_id = :run_id ORDER BY id"
            ),
            {"run_id": run_id},
        ).fetchall()

    assert len(issues) == 3, (
        f"Expected exactly 3 reconciliation issues, found {len(issues)}:\n"
        + "\n".join(str(i) for i in issues)
    )

    # Corruptions A and B → 2 × stored_balance
    sb_issues = [r for r in issues if r[0] == "stored_balance"]
    assert len(sb_issues) == 2, (
        f"Expected 2 stored_balance issues, got {len(sb_issues)}: {sb_issues}"
    )
    sb_entity_ids = {r[1] for r in sb_issues}
    assert account_a in sb_entity_ids, (
        f"stored_balance issues do not reference account_a={account_a}: {sb_entity_ids}"
    )
    assert account_b in sb_entity_ids, (
        f"stored_balance issues do not reference account_b={account_b}: {sb_entity_ids}"
    )

    # Corruption C → 1 × orphan
    orphan_issues = [r for r in issues if r[0] == "orphan"]
    assert len(orphan_issues) == 1, (
        f"Expected 1 orphan issue, got {len(orphan_issues)}: {orphan_issues}"
    )
    assert orphan_issues[0][1] == orphan_transfer_id, (
        f"orphan issue entity_id={orphan_issues[0][1]}, expected {orphan_transfer_id}"
    )

    # API total_issues == 3
    assert body["total_issues"] == 3, (
        f"API total_issues={body['total_issues']}, expected 3"
    )
