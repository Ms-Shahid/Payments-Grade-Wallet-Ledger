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

## Docs

- [docs/schema.md](docs/schema.md) — full database schema with ER diagram
- [docs/isolation.md](docs/isolation.md) — two-session isolation level lab
