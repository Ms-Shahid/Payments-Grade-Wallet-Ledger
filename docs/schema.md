# Schema Documentation

---

## 1. Noun List

Every noun from the requirements is listed below, along with the decision about whether it became a table.

| Noun | Became a table? | Reasoning |
|---|---|---|
| **User** | ✅ Yes → `users` | We need to store name, email, phone, and KYC status per user. |
| **Wallet / Account** | ✅ Yes → `accounts` | Both user wallets and system accounts share the same structure (balance, currency, type). A single table with `is_system` distinguishes the two, which simplifies joins and balance queries. |
| **Currency** | ❌ No | Only INR is supported. Stored as a TEXT column on `accounts` for future extensibility; no separate table needed. |
| **Transfer** | ✅ Yes → `transfers` | The business event that moves money. Needs type, status, amount, timestamps, and links to source/destination accounts. |
| **Ledger entry** | ✅ Yes → `ledger_entries` | The immutable double-entry record. Each transfer writes ≥ 2 rows; the debit/credit direction is an attribute, not a separate entity. |
| **Idempotency key** | ✅ Yes → `idempotency_keys` | Must persist the key, the request hash, and the saved response so that replayed requests return exactly the original result. |
| **Audit log** | ✅ Yes → `audit_logs` | Every status change on a transfer must be recorded with who changed it and when. |
| **Fraud rule** | ✅ Yes → `risk_rules` | Thresholds are stored in the database (not code) so they can be changed without a deployment. |
| **Risk flag / Fraud flag** | ✅ Yes → `risk_flags` | Each flagged transfer needs to record which rule fired and the LLM's explanation and label. |
| **Reconciliation run** | ✅ Yes → `reconciliation_runs` | One row per nightly run stores start/end times, status, and issue count. |
| **Reconciliation issue** | ✅ Yes → `reconciliation_issues` | Each individual mismatch within a run needs its own row: check name, entity ID, expected value, actual value. |
| **Job lock** | ✅ Yes → `job_locks` | One row per background job. `SELECT … FOR UPDATE NOWAIT` on this row prevents concurrent runs. |
| **Balance** | ❌ No | Stored as a column on `accounts`, not a separate table. The trade-off is documented in the README. |
| **Statement** | ❌ No | A virtual concept: querying `ledger_entries` ordered by time. No separate table needed. |
| **Top-up / Withdrawal / Fee / Reversal** | ❌ No | These are values of the `transfer_type` column, not separate entities. |
| **Status** | ❌ No | A TEXT column on `transfers`, `idempotency_keys`, and `reconciliation_runs`. |
| **Platform** | ❌ No | The platform itself is not a data entity. |
| **Admin** | ❌ No | No separate admin table required by the given requirements. `changed_by` on `audit_logs` stores an identifier string. |
| **Q&A question / Answer** | ❌ No | Statement Q&A is a read-only feature. Questions are not persisted; answers come from live ledger queries. |

---

## 2. Cardinality Decisions

| Left entity | Right entity | Cardinality | Foreign key placement | Reasoning |
|---|---|---|---|---|
| `users` | `accounts` | 1 : M | `accounts.user_id` → `users.id` | A user has many wallets; each wallet belongs to at most one user (NULL for system accounts). |
| `accounts` | `transfers` (source) | 1 : M | `transfers.source_account_id` → `accounts.id` | Many transfers can debit the same account. |
| `accounts` | `transfers` (destination) | 1 : M | `transfers.destination_account_id` → `accounts.id` | Many transfers can credit the same account. |
| `transfers` | `ledger_entries` | 1 : M | `ledger_entries.transfer_id` → `transfers.id` | Every transfer writes ≥ 2 ledger entries. |
| `accounts` | `ledger_entries` | 1 : M | `ledger_entries.account_id` → `accounts.id` | Many ledger entries touch the same account over time. |
| `users` | `idempotency_keys` | 1 : M | `idempotency_keys.user_id` → `users.id` | Idempotency keys are scoped per user; uniqueness is enforced on `(user_id, key)`. |
| `idempotency_keys` | `transfers` | 1 : 1 | `transfers.idempotency_key_id` → `idempotency_keys.id` | Each transfer is created by at most one idempotency key; the FK lives on `transfers` to keep `idempotency_keys` clean. |
| `transfers` | `audit_logs` | 1 : M | `audit_logs.transfer_id` → `transfers.id` | A transfer's status can change multiple times; each change is a new audit row. |
| `risk_rules` | `risk_flags` | 1 : M | `risk_flags.rule_id` → `risk_rules.id` | One rule can fire on many transfers. |
| `transfers` | `risk_flags` | 1 : M | `risk_flags.transfer_id` → `transfers.id` | A transfer can be flagged by multiple rules. |
| `reconciliation_runs` | `reconciliation_issues` | 1 : M | `reconciliation_issues.run_id` → `reconciliation_runs.id` | Each run can discover many issues; each issue belongs to one run. |

---

## 3. ASCII ER Diagram

```
users
  PK id BIGINT
  name TEXT
  email TEXT  ──────────────────────────────────────────────────────────────┐
  phone TEXT                                                                │
  kyc_status TEXT                                                           │
  created_at TIMESTAMPTZ                                                    │
      │                                                                     │
      │ 1                                                                   │
      │                                                                     │
      M                                                                     │
accounts                                                                    │
  PK id BIGINT                                                              │
  FK user_id BIGINT ──────────────────────────────────────────────────── users.id (nullable)
  account_type TEXT                                                         │
  name TEXT                                                                 │
  currency TEXT                                                             │
  balance BIGINT                                                            │
  is_system BOOLEAN                                                         │
  created_at TIMESTAMPTZ                                                    │
      │  ╔════════════════╗                                                 │
      │  ║ source (1:M)   ║                                                 │
      │  ╚═══════╤════════╝                                                 │
      M          │                                                          │
      │          M                                                          │
      │      transfers                                                      │
      │        PK id BIGINT                                                 │
      │        FK source_account_id BIGINT ───────────────────── accounts.id
      │        FK destination_account_id BIGINT ──────────────── accounts.id
      │        FK idempotency_key_id BIGINT ──────────────────── idempotency_keys.id
      │        amount BIGINT                                                │
      │        transfer_type TEXT                                           │
      │        status TEXT                                                  │
      │        note TEXT                                                    │
      │        created_at TIMESTAMPTZ                                       │
      │        updated_at TIMESTAMPTZ                                       │
      │            │  1                                                     │
      │            │                                                        │
      │   ┌────────┼──────────────────────────────────────┐                │
      │   │        M                    M                 M                │
      │   │   ledger_entries        audit_logs        risk_flags           │
      │   │    PK id BIGINT          PK id BIGINT      PK id BIGINT        │
      │   │    FK transfer_id ─── transfers.id         FK transfer_id ─── transfers.id
      │   │    FK account_id ─── accounts.id           FK rule_id ─────── risk_rules.id
      │   │    entry_type TEXT    changed_by TEXT       llm_explanation TEXT
      │   │    amount BIGINT      old_status TEXT       llm_label TEXT
      │   │    created_at         new_status TEXT       flagged_at TIMESTAMPTZ
      │   │                       changed_at TIMESTAMPTZ
      │   │
      M   │
idempotency_keys                   risk_rules
  PK id BIGINT                      PK id BIGINT
  FK user_id ────────────── users.id name TEXT
  key TEXT                           rule_type TEXT
  request_hash TEXT                  threshold_amount BIGINT
  status TEXT                        threshold_count INT
  response_code INT                  window_minutes INT
  response_body JSONB                action TEXT ('hold'|'flag')
  created_at TIMESTAMPTZ             is_active BOOLEAN
                                     created_at TIMESTAMPTZ


job_locks                          reconciliation_runs
  PK id BIGINT                       PK id BIGINT
  job_name TEXT (UNIQUE)             started_at TIMESTAMPTZ
  locked_at TIMESTAMPTZ              ended_at TIMESTAMPTZ
                                     status TEXT
                                     total_issues INT
                                         │ 1
                                         │
                                         M
                                     reconciliation_issues
                                       PK id BIGINT
                                       FK run_id ─── reconciliation_runs.id
                                       check_name TEXT
                                       entity_id BIGINT
                                       expected_value TEXT
                                       actual_value TEXT
                                       created_at TIMESTAMPTZ
```

### Key indexes

| Index | Table | Columns | Purpose |
|---|---|---|---|
| `uq_users_email` | `users` | `email` | Unique; enforces no duplicate emails |
| `uq_users_phone` | `users` | `phone` | Unique; enforces no duplicate phones |
| `uq_idempotency_keys_user_key` | `idempotency_keys` | `(user_id, key)` | Unique; idempotency enforcement |
| `idx_ledger_entries_account_id_created_at` | `ledger_entries` | `(account_id, created_at DESC, id DESC)` | Paginated statement queries |
| `idx_ledger_entries_transfer_id` | `ledger_entries` | `transfer_id` | Reconciliation: entries per transfer |
| `idx_transfers_source_account_id` | `transfers` | `source_account_id` | Outbound transfer lookups |
| `idx_transfers_destination_account_id` | `transfers` | `destination_account_id` | Inbound transfer lookups |
| `idx_transfers_created_at_id` | `transfers` | `(created_at DESC, id DESC)` | Paginated transfer history |
| `idx_audit_logs_transfer_id` | `audit_logs` | `transfer_id` | Audit trail per transfer |
