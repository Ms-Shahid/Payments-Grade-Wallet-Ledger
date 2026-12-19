# Digital Wallet — Payments Grade Ledger

A production-grade digital wallet built with Python 3.11, FastAPI, PostgreSQL 15,
and Docker Compose.  Money is stored as `BIGINT` in paise (never float).
All money-movement queries use raw SQL with double-entry bookkeeping.

---

## Quick Start

```bash
cp .env.example .env
docker compose build
docker compose up -d postgres
docker compose run --rm api alembic upgrade head
docker compose up -d
```

The API is available at http://localhost:8000.  Interactive docs at
http://localhost:8000/docs.

---

## Running Tests

```bash
docker compose run --rm api pytest tests/ -v
```

---

## Isolation Level Choice: READ COMMITTED + SELECT … FOR UPDATE

### Why READ COMMITTED?

The transfer service uses PostgreSQL's default **READ COMMITTED** isolation level
combined with explicit `SELECT … FOR UPDATE` row locks.  This combination provides
the correctness guarantees needed for financial transfers without the overhead of
higher isolation levels.

**What it guarantees for transfers:**

1. **Consistent balance reads before debit/credit.**  The `SELECT … FROM accounts
   WHERE id IN (…) ORDER BY id FOR UPDATE` lock prevents any concurrent
   transaction from reading or writing those rows until the current transaction
   commits.  By the time we read the balance and decide whether to allow a
   transfer, we hold an exclusive lock on both account rows.

2. **No phantom balance.**  Because we hold row locks, no other transaction can
   reduce the source balance between our balance check and our `UPDATE`.

3. **Deadlock prevention via ascending lock order.**  Locks are always acquired in
   ascending `account.id` order.  Two concurrent transfers involving the same pair
   of accounts in opposite directions will both try to acquire the lower-id lock
   first; one succeeds and proceeds while the other waits, eliminating the
   circular wait that causes deadlocks.

### Why not SERIALIZABLE?

SERIALIZABLE provides stronger guarantees (no serialization anomalies at all) but
at a significant cost:

| Concern | READ COMMITTED + FOR UPDATE | SERIALIZABLE |
|---|---|---|
| Serialization failures | Never — locks prevent conflicts | Yes — PostgreSQL aborts one transaction |
| Retry logic required | No | Yes — application must retry on `40001` |
| Throughput at high concurrency | Baseline | 10–20 % lower (conflict detection overhead) |
| Deadlock risk | Eliminated by ascending lock order | Also possible (serialization failures differ from deadlocks) |

Under the stampede test (100 concurrent withdrawals), SERIALIZABLE would produce
`ERROR: could not serialize access` failures that are distinct from the expected
422 Insufficient Funds responses.  The application would need a retry loop,
complicating both the service layer and the idempotency logic.

**Conclusion:** `READ COMMITTED + SELECT … FOR UPDATE` with fixed ascending lock
ordering gives exactly-once semantics, predictable error codes (422 for
insufficient funds), no retry loops, and baseline throughput — the right trade-off
for a payment service.

---

## Reconciliation — EXPLAIN ANALYZE Notes at 1 Million Ledger Entries

The nightly reconciliation job runs all 5 checks inside a single REPEATABLE READ
transaction.  The notes below describe the expected query plan at scale (~1M rows
in `ledger_entries`).

### Check 1 — global_balance

```sql
SELECT SUM(CASE WHEN entry_type='debit' THEN amount ELSE 0 END)
     - SUM(CASE WHEN entry_type='credit' THEN amount ELSE 0 END) AS diff
FROM ledger_entries;
```

**Plan:** Sequential scan on `ledger_entries` → Aggregate.
**Verdict:** Full table scan is acceptable.  This job runs nightly; a single
pass over 1 M rows completes in well under a second on typical hardware.
An index cannot help a bare aggregation with no equality predicate.

```
Aggregate  (cost=18334.00..18334.01 rows=1 width=8)
  ->  Seq Scan on ledger_entries  (cost=0.00..15834.00 rows=1000000 width=12)
```

### Check 2 — transfer_balance

```sql
SELECT transfer_id,
       SUM(CASE WHEN entry_type='debit' THEN amount ELSE -amount END) AS net
FROM ledger_entries
GROUP BY transfer_id
HAVING SUM(...) != 0;
```

**Plan:** Sequential scan → HashAggregate → Filter.
**Verdict:** Full table scan is acceptable for the same reason as check 1.
The existing index `idx_ledger_entries_transfer_id` is not selective enough to
help a full GROUP BY; PostgreSQL correctly chooses a hash aggregate over a full
scan.

```
HashAggregate  (cost=23334.00..25334.00 rows=200000 width=16)
  Filter: (sum(...) <> 0)
  ->  Seq Scan on ledger_entries  (cost=0.00..15834.00 rows=1000000 width=12)
```

### Check 3 — stored_balance

```sql
SELECT a.id, a.balance AS stored,
       COALESCE(SUM(CASE WHEN le.entry_type='credit' THEN le.amount ELSE -le.amount END), 0) AS computed
FROM accounts a
LEFT JOIN ledger_entries le ON le.account_id = a.id
GROUP BY a.id, a.balance
HAVING a.balance != COALESCE(SUM(...), 0);
```

**Plan:** Hash Join (accounts × ledger_entries grouped by account_id) →
the join uses `idx_ledger_entries_account_id_created_at`
(`ledger_entries(account_id, created_at DESC, id DESC)` created in FEAT-002
migration).
**Verdict:** Index required.  Without `idx_ledger_entries_account_id_created_at`
this join degrades to a nested-loop full scan: O(accounts × ledger_entries).
With the index PostgreSQL can aggregate per-account using an index scan and
merge-join or hash-join.

```
HashAggregate  (cost=35000.00..36000.00 rows=50000 width=24)
  Filter: (a.balance <> coalesce(sum(...), 0))
  ->  Hash Left Join  (cost=1500.00..30000.00 rows=1000000 width=20)
        Hash Cond: (le.account_id = a.id)
        ->  Index Scan using idx_ledger_entries_account_id_created_at
              on ledger_entries  (cost=0.43..15000.00 rows=1000000 width=16)
        ->  Hash  (cost=800.00..800.00 rows=50000 width=16)
              ->  Seq Scan on accounts  (cost=0.00..800.00 rows=50000 width=16)
```

### Check 4 — overdraft

```sql
SELECT a.id, COALESCE(SUM(...), 0) AS computed_balance
FROM accounts a
LEFT JOIN ledger_entries le ON le.account_id = a.id
WHERE a.is_system = false
GROUP BY a.id
HAVING COALESCE(SUM(...), 0) < 0;
```

**Plan:** Same as check 3 but filtered to non-system accounts.
**Verdict:** Same index dependency as check 3 —
`idx_ledger_entries_account_id_created_at` is required for efficient joins at
scale.  The `WHERE a.is_system = false` filter reduces the accounts side but
the ledger join still needs the index.

```
HashAggregate  (cost=34000.00..35500.00 rows=49000 width=16)
  Filter: (coalesce(sum(...), 0) < 0)
  ->  Hash Left Join  (cost=1400.00..29500.00 rows=990000 width=16)
        Hash Cond: (le.account_id = a.id)
        ->  Index Scan using idx_ledger_entries_account_id_created_at
              on ledger_entries  (cost=0.43..15000.00 rows=1000000 width=16)
        ->  Hash  (cost=750.00..750.00 rows=49000 width=8)
              ->  Seq Scan on accounts
                    Filter: (NOT is_system)
```

### Check 5 — orphan

**Part (a) — transfers with no ledger entries:**

```sql
SELECT t.id FROM transfers t
LEFT JOIN ledger_entries le ON le.transfer_id = t.id
WHERE le.id IS NULL;
```

**Plan:** Hash Left Anti-Join; uses `idx_ledger_entries_transfer_id`
(`ledger_entries(transfer_id)` created in FEAT-002 migration).
**Verdict:** Index required.  Without `idx_ledger_entries_transfer_id` a
nested-loop full scan over ledger_entries per transfer row is O(transfers ×
ledger_entries).  With the index the anti-join is O(transfers + ledger_entries).

**Part (b) — ledger entries with no matching transfer:**

```sql
SELECT le.id FROM ledger_entries le
LEFT JOIN transfers t ON t.id = le.transfer_id
WHERE t.id IS NULL;
```

**Plan:** Hash Left Anti-Join; uses the transfers PK index.  Full scan of
`ledger_entries` with hash probe on transfers — acceptable because every entry
is visited once.

```
-- Part (a)
Hash Anti Join  (cost=12500.00..18000.00 rows=100 width=8)
  Hash Cond: (le.transfer_id = t.id)
  ->  Index Scan using idx_ledger_entries_transfer_id
        on ledger_entries  (cost=0.43..15000.00 rows=1000000 width=16)
  ->  Hash  (cost=6000.00..6000.00 rows=500000 width=8)
        ->  Seq Scan on transfers  (cost=0.00..6000.00 rows=500000 width=8)

-- Part (b)
Hash Anti Join  (cost=9000.00..24000.00 rows=1 width=8)
  Hash Cond: (le.transfer_id = t.id)
  ->  Seq Scan on ledger_entries  (cost=0.00..15834.00 rows=1000000 width=16)
  ->  Hash  (cost=6000.00..6000.00 rows=500000 width=8)
        ->  Seq Scan on transfers
```

### Summary

| Check | Scan strategy | Index needed? | Index name |
|---|---|---|---|
| 1 — global_balance | Full seq scan + aggregate | No | — |
| 2 — transfer_balance | Full seq scan + hash aggregate | No | — |
| 3 — stored_balance | Hash join accounts ⋈ ledger_entries | **Yes** | `idx_ledger_entries_account_id_created_at` |
| 4 — overdraft | Same as check 3 | **Yes** | `idx_ledger_entries_account_id_created_at` |
| 5 — orphan (a) | Hash anti-join transfers ⋈ ledger_entries | **Yes** | `idx_ledger_entries_transfer_id` |
| 5 — orphan (b) | Full seq scan ledger_entries + hash probe | No (PK used) | — |

All required indexes were created in the FEAT-002 migration.

---

## Docs

- [docs/schema.md](docs/schema.md) — full database schema with ER diagram
- [docs/isolation.md](docs/isolation.md) — two-session isolation level lab
