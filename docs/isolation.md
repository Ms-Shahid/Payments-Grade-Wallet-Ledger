# Transaction Isolation Levels — Two-Session Lab

This lab shows how PostgreSQL's four isolation levels affect concurrent reads and
writes.  Run each section in two separate `psql` sessions connected to the wallet
database.

---

## Section A — READ COMMITTED

**Behaviour:** a statement sees only rows committed before that statement began.
Two reads in the same transaction may see different values if another transaction
commits between them.

```
-- Setup (run once before the lab)
INSERT INTO accounts (user_id, account_type, name, currency, balance, is_system)
VALUES (NULL, 'system', 'lab_account', 'INR', 1000, true)
RETURNING id;
-- Note the id; replace 999 below with the actual id.

-- Session A
BEGIN;  -- isolation level defaults to READ COMMITTED
SELECT balance FROM accounts WHERE id = 999;
-- Expected output:
--  balance
-- ---------
--     1000

-- Session B (while Session A's transaction is open)
BEGIN;
UPDATE accounts SET balance = 2000 WHERE id = 999;
COMMIT;

-- Session A (continuing the same transaction)
SELECT balance FROM accounts WHERE id = 999;
-- Expected output:
--  balance
-- ---------
--     2000   ← Session A now sees Session B's committed change

COMMIT;
```

**Takeaway:** under READ COMMITTED the same SELECT can return different rows within
one transaction once another transaction commits.

---

## Section B — REPEATABLE READ

**Behaviour:** a transaction sees a consistent snapshot of the database as of the
moment it begins.  Rows read once will not change even if another transaction
commits updates during the transaction.

```
-- Session A
BEGIN ISOLATION LEVEL REPEATABLE READ;
SELECT balance FROM accounts WHERE id = 999;
-- Expected output:
--  balance
-- ---------
--     2000   (from Section A's final state)

-- Session B (while Session A's transaction is open)
BEGIN;
UPDATE accounts SET balance = 3000 WHERE id = 999;
COMMIT;

-- Session A (continuing the same transaction)
SELECT balance FROM accounts WHERE id = 999;
-- Expected output:
--  balance
-- ---------
--     2000   ← Session A still sees its snapshot value

COMMIT;

-- After both transactions commit, the actual value is 3000.
SELECT balance FROM accounts WHERE id = 999;
--  balance
-- ---------
--     3000
```

**Takeaway:** under REPEATABLE READ the snapshot is frozen at transaction start;
concurrent commits do not affect what you read within your transaction.

---

## Section C — SERIALIZABLE

**Behaviour:** transactions execute as if they ran one at a time (serially).
PostgreSQL detects read/write conflicts and aborts one of the concurrent
transactions with `ERROR: could not serialize access due to read/write
dependencies among transactions`.

```
-- Session A
BEGIN ISOLATION LEVEL SERIALIZABLE;
SELECT balance FROM accounts WHERE id = 999;
-- Expected output:
--  balance
-- ---------
--     3000

-- Session B
BEGIN ISOLATION LEVEL SERIALIZABLE;
SELECT balance FROM accounts WHERE id = 999;
-- Expected output:
--  balance
-- ---------
--     3000

-- Session A: write based on what it read
UPDATE accounts SET balance = balance - 500 WHERE id = 999;

-- Session B: also write based on what it read (concurrent)
UPDATE accounts SET balance = balance - 300 WHERE id = 999;

-- Session A COMMIT
COMMIT;
-- Expected: COMMIT (succeeds)

-- Session B COMMIT
COMMIT;
-- Expected:
-- ERROR:  could not serialize access due to read/write dependencies
--         among transactions
-- DETAIL: Reason code: Canceled on identification as a pivot, during commit attempt.
-- HINT:   The transaction might succeed if retried.

-- After Session A commits:
SELECT balance FROM accounts WHERE id = 999;
--  balance
-- ---------
--     2500
```

**Takeaway:** SERIALIZABLE catches anomalies that REPEATABLE READ allows, but it
causes serialization failures that require retry logic and reduce throughput.

---

## Section D — REPEATABLE READ with JOIN

**Behaviour:** the snapshot guarantee holds across all tables accessed in the
transaction, including those reached via JOINs.

```
-- Session A
BEGIN ISOLATION LEVEL REPEATABLE READ;
SELECT a.id, a.balance, le.entry_type, le.amount
FROM accounts a
JOIN ledger_entries le ON le.account_id = a.id
WHERE a.id = 999
ORDER BY le.id;
-- Expected output: current snapshot of accounts + ledger_entries

-- Session B: add a new ledger entry and update balance
BEGIN;
INSERT INTO ledger_entries (transfer_id, account_id, entry_type, amount)
-- (assumes a transfer row exists; adjust transfer_id as needed)
VALUES (1, 999, 'credit', 100);
UPDATE accounts SET balance = balance + 100 WHERE id = 999;
COMMIT;

-- Session A: re-run the same JOIN
SELECT a.id, a.balance, le.entry_type, le.amount
FROM accounts a
JOIN ledger_entries le ON le.account_id = a.id
WHERE a.id = 999
ORDER BY le.id;
-- Expected output: IDENTICAL to the first read.
-- Session B's new ledger entry and updated balance are NOT visible.

COMMIT;
```

**Takeaway:** under REPEATABLE READ the snapshot covers all tables in the
transaction, so a JOIN on two tables returns a consistent view even when another
transaction has committed changes to either table between the two SELECTs.
