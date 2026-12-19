#!/usr/bin/env python3
"""
Seed script: create 1 000 users, 2 000 wallets (2 per user), top up each
wallet with a random amount between 10 000 and 100 000 paise, then create
100 000 peer transfers between random wallet pairs.

Uses psycopg2 directly with batch inserts for performance.
Fixed random seed (42) for reproducibility.
Prints progress every 10 000 transfers.

Usage:
    docker compose run --rm api python scripts/seed.py
"""

import os
import random
import sys
import time
import uuid

import psycopg2
import psycopg2.extras

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg2://wallet:wallet@postgres:5432/wallet",
)
# psycopg2 uses plain postgresql:// prefix
DSN = DATABASE_URL.replace("postgresql+psycopg2://", "postgresql://")

NUM_USERS = 1_000
WALLETS_PER_USER = 2
NUM_TRANSFERS = 100_000
MIN_TOPUP_PAISE = 10_000
MAX_TOPUP_PAISE = 100_000
PROGRESS_EVERY = 10_000
RANDOM_SEED = 42

rng = random.Random(RANDOM_SEED)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_system_account_id(cur, name: str) -> int:
    cur.execute(
        "SELECT id FROM accounts WHERE name = %s AND is_system = true", (name,)
    )
    row = cur.fetchone()
    if row is None:
        raise RuntimeError(f"System account '{name}' not found — run migrations first")
    return row[0]


def next_id(cur, seq_name: str) -> int:
    cur.execute(f"SELECT nextval('{seq_name}')")
    return cur.fetchone()[0]


def nextval_batch(cur, seq_name: str, n: int) -> list[int]:
    """Fetch n sequential IDs from a sequence."""
    cur.execute(
        "SELECT nextval(%s) FROM generate_series(1, %s)",
        (seq_name, n),
    )
    return [row[0] for row in cur.fetchall()]


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    print("Connecting to database...")
    conn = psycopg2.connect(DSN)
    conn.autocommit = False
    cur = conn.cursor()

    try:
        print("Fetching system account IDs...")
        cash_in_id = get_system_account_id(cur, "Cash In")
        cash_out_id = get_system_account_id(cur, "Cash Out")
        print(f"  cash_in={cash_in_id}, cash_out={cash_out_id}")

        # ------------------------------------------------------------------ #
        # 1. Create 1 000 users
        # ------------------------------------------------------------------ #
        print(f"\nCreating {NUM_USERS} users...")
        t0 = time.perf_counter()
        user_ids = nextval_batch(cur, "users_id_seq", NUM_USERS)

        users_data = [
            (
                uid,
                f"Seed User {i}",
                f"seed_{uid}@example.com",
                f"+91{str(uid).zfill(10)}",
                "verified",
            )
            for i, uid in enumerate(user_ids, start=1)
        ]
        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO users (id, name, email, phone, kyc_status)
            VALUES %s
            """,
            users_data,
        )
        conn.commit()
        print(f"  Done in {time.perf_counter() - t0:.2f}s")

        # ------------------------------------------------------------------ #
        # 2. Create 2 wallets per user (2 000 wallets total)
        # ------------------------------------------------------------------ #
        print(f"\nCreating {NUM_USERS * WALLETS_PER_USER} wallets...")
        t0 = time.perf_counter()
        total_wallets = NUM_USERS * WALLETS_PER_USER
        wallet_ids = nextval_batch(cur, "accounts_id_seq", total_wallets)

        wallets_data = []
        user_wallet_map: dict[int, list[int]] = {}  # user_id → [wallet_id, ...]
        idx = 0
        for uid in user_ids:
            user_wallet_map[uid] = []
            for w in range(WALLETS_PER_USER):
                wid = wallet_ids[idx]
                idx += 1
                wallets_data.append(
                    (wid, uid, "wallet", f"Wallet {w + 1}", "INR", 0, False)
                )
                user_wallet_map[uid].append(wid)

        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO accounts (id, user_id, account_type, name, currency, balance, is_system)
            VALUES %s
            """,
            wallets_data,
        )
        conn.commit()
        print(f"  Done in {time.perf_counter() - t0:.2f}s")

        all_wallet_ids = wallet_ids  # flat list of all wallet IDs

        # ------------------------------------------------------------------ #
        # 3. Top up each wallet
        # ------------------------------------------------------------------ #
        print(f"\nTopping up {total_wallets} wallets...")
        t0 = time.perf_counter()

        topup_amounts: dict[int, int] = {}  # wallet_id → amount
        for wid in all_wallet_ids:
            topup_amounts[wid] = rng.randint(MIN_TOPUP_PAISE, MAX_TOPUP_PAISE)

        # Fetch transfer IDs for top-ups
        topup_transfer_ids = nextval_batch(cur, "transfers_id_seq", total_wallets)
        topup_transfers_data = [
            (
                topup_transfer_ids[i],
                cash_in_id,
                all_wallet_ids[i],
                topup_amounts[all_wallet_ids[i]],
                "topup",
                "completed",
                None,  # note
                None,  # idempotency_key_id
            )
            for i in range(total_wallets)
        ]
        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO transfers
                (id, source_account_id, destination_account_id, amount,
                 transfer_type, status, note, idempotency_key_id)
            VALUES %s
            """,
            topup_transfers_data,
        )

        # Ledger entries for top-ups
        topup_ledger_ids = nextval_batch(cur, "ledger_entries_id_seq", total_wallets * 2)
        topup_ledger_data = []
        for i in range(total_wallets):
            tid = topup_transfer_ids[i]
            wid = all_wallet_ids[i]
            amt = topup_amounts[wid]
            topup_ledger_data.append((topup_ledger_ids[i * 2],     tid, cash_in_id, "debit",  amt))
            topup_ledger_data.append((topup_ledger_ids[i * 2 + 1], tid, wid,         "credit", amt))

        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO ledger_entries (id, transfer_id, account_id, entry_type, amount)
            VALUES %s
            """,
            topup_ledger_data,
        )

        # Update wallet balances
        psycopg2.extras.execute_values(
            cur,
            """
            UPDATE accounts AS a
            SET balance = v.amount
            FROM (VALUES %s) AS v(id, amount)
            WHERE a.id = v.id
            """,
            [(wid, topup_amounts[wid]) for wid in all_wallet_ids],
        )
        conn.commit()
        print(f"  Done in {time.perf_counter() - t0:.2f}s")

        # ------------------------------------------------------------------ #
        # 4. Create 100 000 peer transfers
        # ------------------------------------------------------------------ #
        print(f"\nCreating {NUM_TRANSFERS} peer transfers...")
        t0 = time.perf_counter()

        # Working balances (in-memory) to prevent overdrafts
        balances: dict[int, int] = {wid: topup_amounts[wid] for wid in all_wallet_ids}

        transfer_rows = []
        ledger_rows = []

        transfer_ids_batch = nextval_batch(cur, "transfers_id_seq", NUM_TRANSFERS)
        # We'll need 2 ledger entries per transfer; pre-fetch IDs
        ledger_ids_batch = nextval_batch(cur, "ledger_entries_id_seq", NUM_TRANSFERS * 2)

        created = 0
        attempted = 0
        ti = 0  # transfer index
        li = 0  # ledger entry index

        # Keep trying until we have NUM_TRANSFERS or we give up
        max_attempts = NUM_TRANSFERS * 5
        while created < NUM_TRANSFERS and attempted < max_attempts:
            attempted += 1

            src_wid = rng.choice(all_wallet_ids)
            dst_wid = rng.choice(all_wallet_ids)
            if src_wid == dst_wid:
                continue

            src_balance = balances[src_wid]
            if src_balance < 100:
                continue

            # Transfer 1-20% of source balance
            max_pct = max(1, src_balance // 5)
            amount = rng.randint(1, max_pct)
            if amount > src_balance:
                continue

            tid = transfer_ids_batch[ti]
            le_debit_id = ledger_ids_batch[li]
            le_credit_id = ledger_ids_batch[li + 1]
            ti += 1
            li += 2

            transfer_rows.append((
                tid,
                src_wid,
                dst_wid,
                amount,
                "transfer",
                "completed",
                None,
                None,
            ))
            ledger_rows.append((le_debit_id,  tid, src_wid, "debit",  amount))
            ledger_rows.append((le_credit_id, tid, dst_wid, "credit", amount))

            balances[src_wid] -= amount
            balances[dst_wid] += amount
            created += 1

            if created % PROGRESS_EVERY == 0:
                print(f"  ... {created} transfers prepared ({time.perf_counter() - t0:.1f}s)")

        if created < NUM_TRANSFERS:
            print(
                f"WARNING: Only {created} of {NUM_TRANSFERS} transfers created "
                f"(insufficient balances after {attempted} attempts). "
                "Proceeding with what we have.",
                file=sys.stderr,
            )

        # Batch insert transfers
        print(f"  Inserting {len(transfer_rows)} transfer rows...")
        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO transfers
                (id, source_account_id, destination_account_id, amount,
                 transfer_type, status, note, idempotency_key_id)
            VALUES %s
            """,
            transfer_rows,
            page_size=5_000,
        )

        # Batch insert ledger entries
        print(f"  Inserting {len(ledger_rows)} ledger entry rows...")
        psycopg2.extras.execute_values(
            cur,
            """
            INSERT INTO ledger_entries (id, transfer_id, account_id, entry_type, amount)
            VALUES %s
            """,
            ledger_rows,
            page_size=10_000,
        )

        # Update final account balances
        print("  Updating account balances...")
        psycopg2.extras.execute_values(
            cur,
            """
            UPDATE accounts AS a
            SET balance = v.balance
            FROM (VALUES %s) AS v(id, balance)
            WHERE a.id = v.id
            """,
            [(wid, bal) for wid, bal in balances.items()],
            page_size=2_000,
        )

        conn.commit()
        elapsed = time.perf_counter() - t0
        print(f"  Done: {created} transfers in {elapsed:.2f}s")

        # ------------------------------------------------------------------ #
        # Summary
        # ------------------------------------------------------------------ #
        cur.execute("SELECT COUNT(*) FROM users")
        u_count = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM accounts WHERE is_system = false")
        a_count = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM transfers")
        t_count = cur.fetchone()[0]

        print(
            f"\nSeed complete:\n"
            f"  users:    {u_count}\n"
            f"  wallets:  {a_count}\n"
            f"  transfers:{t_count}\n"
        )

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
