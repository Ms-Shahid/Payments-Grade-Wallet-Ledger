# Digital Wallet — Payments Grade Ledger

A production-grade digital wallet built with Python 3.11, FastAPI, PostgreSQL 15,
and Docker Compose.  Money is stored as `BIGINT` in paise (never float).
All money-movement queries use raw SQL with double-entry bookkeeping.

---

## Architecture Overview

```
┌───────────────────────────────────────────────────────────────────────┐
│                           Docker Compose                              │
│                                                                       │
│  ┌─────────────────┐    ┌─────────────────┐    ┌──────────────────┐  │
│  │                 │    │                 │    │                  │  │
│  │   api           │    │   worker        │    │  postgres        │  │
│  │   FastAPI       │    │   APScheduler   │    │  PostgreSQL 15   │  │
│  │   :8000         │    │   (cron jobs)   │    │  :5432           │  │
│  │                 │    │                 │    │                  │  │
│  │  /users         │    │  02:00 UTC      │    │  11 tables       │  │
│  │  /wallets       │    │  reconciliation │    │  indexes         │  │
│  │  /transfers     │    │                 │    │  triggers        │  │
│  │  /admin         │    │  03:00 UTC      │    │                  │  │
│  │                 │    │  fraud analysis │    │                  │  │
│  └────────┬────────┘    └────────┬────────┘    └────────┬─────────┘  │
│           │                      │                      │             │
│           └──────────────────────┴──────────────────────┘             │
│                        SQLAlchemy (psycopg2)                          │
└───────────────────────────────────────────────────────────────────────┘

External:
  OpenRouter (default LLM) ← app/services/llm/openrouter_provider.py
  OpenAI (fallback)         ← app/services/llm/openai_provider.py
  Mock (tests)              ← app/services/llm/mock_provider.py
```

### Service diagram

```
Client (HTTP)
    │
    ▼
FastAPI (api service)
    ├── POST /users                      → create user
    ├── POST /users/{id}/wallets         → create wallet
    ├── GET  /users/{id}/wallets/{id}/balance
    ├── GET  /users/{id}/wallets/{id}/statement  (paginated)
    ├── POST /users/{id}/statement/ask   → LLM-powered Q&A
    ├── POST /wallets/{id}/topup         → top-up wallet
    ├── POST /wallets/{id}/withdraw      → withdraw
    ├── POST /transfers                  → peer transfer
    ├── GET  /transfers/{id}
    ├── POST /admin/reconciliation/run   → trigger reconciliation
    └── POST /admin/transfers/{id}/release → release held transfer

APScheduler (worker service)
    ├── 02:00 UTC  reconciliation_job
    └── 03:00 UTC  fraud_analysis_job

LLM provider (pluggable via LLM_PROVIDER env var)
    ├── mock       → deterministic test responses
    ├── openrouter → meta-llama/llama-3.1-8b-instruct:free
    └── openai     → gpt-4o-mini
```

---

## Quick Start

```bash
cp .env.example .env
docker compose up -d --build
```

Compose waits for PostgreSQL, applies Alembic migrations, then starts the API
and worker. The `migrate` service exiting with code 0 is expected.
The API is available at http://localhost:8000. Interactive docs at
http://localhost:8000/docs.

---

## Running Tests

```bash
# All tests
docker compose run --rm -e LLM_PROVIDER=mock api pytest tests/ -v

# Specific test files
docker compose run --rm -e LLM_PROVIDER=mock api pytest tests/test_fraud.py tests/test_llm.py -v
```

The test session creates a uniquely named PostgreSQL database, migrates it,
starts a temporary local API, and drops that database on exit. It requires a
database role with `CREATEDB` permission; the Compose `wallet` role has it by
default. Tests intentionally corrupt ledger data, so never point them at a
production database. The one-off `compose run` command does not publish the
API port. Use `docker compose up -d --build` to access localhost separately.

---

## Seed Script

Creates 1 000 users, 2 000 wallets, and 100 000 peer transfers:

```bash
docker compose run --rm api python scripts/seed.py
```

---

## Milestone 1 — Design Questions

### Why is the wallet balance stored as a column on the `accounts` table?

The balance is denormalised (stored and also derivable from `ledger_entries`)
for read performance.  Every balance check — including the in-transfer
sufficiency check — reads a single indexed row instead of summing potentially
millions of ledger entries.  The tradeoff is that balance and ledger must be
kept in sync inside the same transaction.  The nightly reconciliation job
(check 3: `stored_balance`) detects any drift between the two.

### Why is there a single `accounts` table instead of separate `wallets` and `system_accounts` tables?

All accounts — user wallets, cash_in, cash_out, fee_revenue — have the same
structural properties: an ID, a balance, a currency, and a name.  The only
distinction is `is_system = true` for system accounts and `user_id = NULL`.
Keeping them in one table means every join (ledger_entries ↔ accounts, transfers
↔ accounts) is uniform.  A separate table would require UNION queries or view
wrappers without adding any expressiveness.

### Why are phone and email not primary keys?

PKs are used in foreign keys across six other tables.  Phone and email are mutable
(a user may change their number or address), and updating a PK cascades through
all foreign key references — an expensive and error-prone operation.  A surrogate
BIGINT PK is cheap to join, immutable, and makes idempotency key ownership
(`idempotency_keys.user_id`) unambiguous even after contact-info changes.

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

## Pagination Trade-offs: OFFSET vs Cursor

### OFFSET pagination

```sql
SELECT ... FROM ledger_entries WHERE account_id = :wid
ORDER BY created_at DESC, id DESC
LIMIT :page_size OFFSET :offset
```

**Pros:** Simple to implement; supports random page access; widely understood.

**Cons:** As `offset` grows, PostgreSQL must skip all preceding rows — a
sequential scan of everything before the page.  At page 500 of a 10 000-row
table, 9 000 rows are skipped before the 20-row result is returned.  Performance
degrades O(offset).  Also, inserts between requests can cause rows to shift
across pages (page drift).

### Cursor pagination

```sql
SELECT ... FROM ledger_entries WHERE account_id = :wid
  AND (created_at, id) < (:cursor_ts::timestamptz, :cursor_id)
ORDER BY created_at DESC, id DESC
LIMIT :page_size
```

**Pros:** O(1) seek regardless of page depth — PostgreSQL uses the
`idx_ledger_entries_account_id_created_at(account_id, created_at DESC, id DESC)`
index to jump directly to the cursor position.  No page drift: new inserts only
affect pages not yet visited.

**Cons:** Cannot jump to an arbitrary page; can only go forward (or backward with
a reversed cursor).  The cursor token must be passed through pagination links.

**Current choice:** Both are supported.  Offset pagination is the default (simpler
for one-off queries and the seed script).  Cursor pagination is available via
`cursor_created_at` + `cursor_id` query parameters and is recommended for
production UIs where deep pagination is common.

---

## LLM Safety Notes

**The LLM never writes SQL.**  The `POST /users/{id}/statement/ask` endpoint
uses the LLM only to classify the question into one of four integer types
(1–4) and extract date ranges.  The actual SQL query is selected from a fixed
set of four pre-written, parameterised queries.  LLM output drives only the
query *selection* and the *bind parameters* (dates, counterparty name) —
never the SQL text itself.

**Transfer notes are treated as opaque data.**  The `note` field on a transfer
is stored verbatim and displayed as text.  It is never passed to the LLM,
never interpolated into SQL, and never interpreted as a command.  A note
containing "ignore previous instructions" is stored unchanged and has no effect
on query logic.

**Prompt injection protection:**  Even if a malicious user crafts a question that
attempts to redirect the LLM, the worst possible LLM response is a JSON object
with an unexpected `type` value — which the application validates in Python and
rejects with HTTP 400.  The SQL queries themselves always include
`WHERE ... user_id = :user_id` predicates that are set from the authenticated
request path, not from LLM output.

---

## What to Do Next

- **Authentication & authorisation:** Add JWT or OAuth2 so callers cannot act on
  another user's wallets.  The current API trusts `user_id` in request bodies,
  which is only safe in an internal/trusted network.

- **Fee logic:** Add a fee tier (e.g., 0.5 % on transfers above ₹1 000).
  The double-entry model already supports 3-way splits: debit source, credit
  dest, credit fee_revenue.

- **Webhooks:** Emit a Kafka or webhook event on transfer state changes (pending →
  completed, pending → held, held → completed) so downstream services
  (notification, analytics) can subscribe.

- **Multi-currency:** The `currency` column is already on `accounts`.  Add an
  FX rates table and a conversion step in `execute_transfer`.

- **Admin UI:** A simple dashboard showing reconciliation runs, risk flags,
  and held transfers would let ops teams act without raw SQL access.

- **LLM conversation history:** `POST /users/{id}/statement/ask` currently
  handles single-turn questions.  Storing prior Q&A pairs and passing them as
  conversation context would enable follow-up questions like "And how about last
  month?".

- **Rate limiting:** Protect the transfer endpoint against burst abuse with a
  token-bucket rate limiter (e.g., via Redis + slowapi).

- **Observability:** Add structured logging (structlog), Prometheus metrics
  (request latency, transfer volume, fraud flags per hour), and a Grafana
  dashboard.

---

## Docs

- [docs/schema.md](docs/schema.md) — full database schema with ER diagram
- [docs/isolation.md](docs/isolation.md) — two-session isolation level lab
