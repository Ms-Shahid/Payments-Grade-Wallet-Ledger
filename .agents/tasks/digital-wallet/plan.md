# Implementation Plan — Digital Wallet Backend

This plan builds a complete digital wallet backend in five sequential features, each corresponding to one project milestone. Each feature leaves the codebase in a deployable, test-passing state.

---

- [ ] 1. **Project scaffold, configuration, and Docker infrastructure**
      Create the foundational project skeleton: `Dockerfile`, `docker-compose.yml`, `.env.example`, `app/main.py`, `app/config.py`, `app/database.py`, `requirements.txt`, and `alembic/env.py`. The API service runs with uvicorn, the worker service runs the APScheduler loop, and the postgres service has a healthcheck that the other two depend on. All env vars (`DATABASE_URL`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `LLM_PROVIDER`) are sourced from `.env`.
      Files: `Dockerfile`, `docker-compose.yml`, `.env.example`, `requirements.txt`, `app/__init__.py`, `app/main.py`, `app/config.py`, `app/database.py`, `alembic/env.py`, `alembic/alembic.ini`
      Verify: `docker compose build` exits 0; `docker compose up -d postgres` starts and passes healthcheck.

- [ ] 2. **Milestone 1 — Schema, migrations, and schema documentation**  *(depends on item 1)*
      Define all 11 tables as SQLAlchemy `Table` objects (metadata only — no ORM relationships used for queries): `users`, `accounts`, `transfers`, `ledger_entries`, `idempotency_keys`, `audit_logs`, `risk_rules`, `risk_flags`, `job_locks`, `reconciliation_runs`, `reconciliation_issues`. Write an Alembic migration that creates the full schema from an empty database, including all constraints (non-negative balance check on user wallets, `(user_id, key)` unique on `idempotency_keys`, trigger blocking UPDATE/DELETE on `ledger_entries`, indexes for statement query and foreign keys). Seed the three system accounts (`cash_in`, `cash_out`, `fee_revenue`) in a data migration. Write `docs/schema.md` (noun list, cardinality table, ASCII ER diagram).
      Files: `app/models/__init__.py`, `app/models/tables.py`, `alembic/versions/0001_initial_schema.py`, `alembic/versions/0002_seed_system_accounts.py`, `docs/schema.md`
      Verify: `docker compose run --rm api alembic upgrade head` exits 0; `docker compose run --rm api python -c "from app.models.tables import metadata; print(list(metadata.tables.keys()))"` prints all 11 table names.

- [ ] 3. **Core API routers and transfer service (Milestones 2 & 3)**  *(depends on item 2)*
      Implement all API endpoints and the transfer service with idempotency, row-locks, and double-entry ledger writes. The transfer service (`app/services/transfer.py`) uses raw SQL throughout: `SELECT ... FOR UPDATE` on both account rows ordered by ascending id, inserts the idempotency key as the first statement in the transaction, inserts the transfer, inserts ≥2 balanced ledger entries, and updates stored balances. All POSTs validate the `Idempotency-Key` header (400 if absent). Same key + different body → 422. Implement all 11 endpoints listed in the spec. Add consistent `{"code","message","request_id"}` error shape via a FastAPI exception handler. Implement LIMIT/OFFSET pagination on the statement endpoint (bonus cursor pagination also included). Write `docs/isolation.md` with the two-session isolation-level lab. Update `README.md` with isolation level justification.
      Files: `app/routers/__init__.py`, `app/routers/users.py`, `app/routers/wallets.py`, `app/routers/transfers.py`, `app/routers/admin.py`, `app/services/__init__.py`, `app/services/transfer.py`, `app/services/idempotency.py`, `docs/isolation.md`
      Verify: `docker compose up -d` then `docker compose run --rm api pytest tests/test_stampede.py tests/test_idempotency.py -x` — stampede test passes 20 runs, all idempotency acceptance tests pass.

- [ ] 4. **Milestone 4 — Nightly reconciliation job**  *(depends on item 3)*
      Implement `app/services/reconciliation.py` with 5 SQL checks inside a single `REPEATABLE READ` transaction. Use `SELECT ... FOR UPDATE NOWAIT` on `job_locks` to prevent concurrent runs. Write results to `reconciliation_runs` and `reconciliation_issues`. Schedule via APScheduler in `app/jobs/reconciliation_job.py` (the worker service entry point). Wire the `POST /admin/reconciliation/run` endpoint to trigger it synchronously. Write the acceptance test (`tests/test_reconciliation.py`): seed 10 000 transfers, corrupt 3 rows directly in DB, assert the job finds exactly those 3 issues.
      Files: `app/services/reconciliation.py`, `app/jobs/__init__.py`, `app/jobs/reconciliation_job.py`, `app/jobs/fraud_analysis_job.py` (stub), `tests/test_reconciliation.py`
      Verify: `docker compose run --rm api pytest tests/test_reconciliation.py -v` — all reconciliation acceptance tests pass.

- [ ] 5. **Milestone 5 — Fraud rules, LLM adapter, and statement Q&A**  *(depends on item 4)*
      Implement the LLM provider pattern: `app/services/llm/interface.py` (Protocol), `app/services/llm/openai_provider.py`, `app/services/llm/openrouter_provider.py`, `app/services/llm/mock_provider.py` (returns fixed JSON, no network). The `LLM_PROVIDER` env var selects the active provider at startup; default is `openrouter`. Add fraud rule evaluation in `app/services/fraud.py`: query `risk_rules` table inside the transfer transaction before commit; held transfers insert a `risk_flags` row and return status `held` without committing ledger entries. Complete `app/jobs/fraud_analysis_job.py`: for each transfer flagged today, send rule + last 10 transfers to LLM, save 2-sentence explanation + label to `risk_flags`. Implement `POST /users/{id}/statement/ask`: parse question via LLM (JSON only), validate question type in app code, run parameterised SQL, return answer + transfer IDs. The LLM never writes SQL; transfer notes are passed as opaque strings. Add `POST /admin/transfers/{id}/release` endpoint. Write all tests: `tests/test_fraud.py`, `tests/test_llm.py` (10 Q&A pairs + prompt-injection test, all using mock provider). Write `scripts/seed.py` (1 000 users, 2 000 wallets, 100 000 transfers). Complete `README.md`.
      Files: `app/services/llm/__init__.py`, `app/services/llm/interface.py`, `app/services/llm/openai_provider.py`, `app/services/llm/openrouter_provider.py`, `app/services/llm/mock_provider.py`, `app/services/fraud.py`, `app/jobs/fraud_analysis_job.py`, `app/routers/admin.py` (extend), `tests/test_fraud.py`, `tests/test_llm.py`, `scripts/seed.py`, `README.md`
      Verify: `docker compose run --rm api pytest tests/test_fraud.py tests/test_llm.py -v` — all fraud and LLM tests pass including prompt-injection test; `docker compose run --rm api python scripts/seed.py` completes without error.

---

## Digest

| File | Block / purpose | Test coverage | Build/test command |
|---|---|---|---|
| `app/main.py` | FastAPI app factory, middleware, exception handler | All route tests | `pytest tests/` |
| `app/config.py` | Pydantic settings from env | — | `docker compose build` |
| `app/database.py` | SQLAlchemy engine + `get_db` dependency | All DB tests | `pytest tests/` |
| `app/models/tables.py` | 11 `Table` definitions with constraints | Schema migration test | `alembic upgrade head` |
| `alembic/versions/0001_initial_schema.py` | Full DDL: tables, constraints, trigger, indexes | Migration smoke | `alembic upgrade head` |
| `alembic/versions/0002_seed_system_accounts.py` | Insert `cash_in`, `cash_out`, `fee_revenue` | — | `alembic upgrade head` |
| `app/services/transfer.py` | `execute_transfer()` — raw SQL, `SELECT … FOR UPDATE` by ascending id, idempotency insert first | `test_stampede.py`, `test_idempotency.py` | `pytest tests/test_stampede.py tests/test_idempotency.py` |
| `app/services/idempotency.py` | `check_or_create_key()`, `save_response()` | `test_idempotency.py` | `pytest tests/test_idempotency.py` |
| `app/services/reconciliation.py` | 5 SQL checks in REPEATABLE READ, `job_locks` NOWAIT | `test_reconciliation.py` | `pytest tests/test_reconciliation.py` |
| `app/services/fraud.py` | Rule evaluation inside transfer tx | `test_fraud.py` | `pytest tests/test_fraud.py` |
| `app/services/llm/interface.py` | `LLMProvider` Protocol | `test_llm.py` | `pytest tests/test_llm.py` |
| `app/services/llm/mock_provider.py` | Fixed-JSON mock, no network | `test_llm.py` | `pytest tests/test_llm.py` |
| `app/services/llm/openai_provider.py` | OpenAI REST call | Integration only | — |
| `app/services/llm/openrouter_provider.py` | OpenRouter REST call | Integration only | — |
| `app/jobs/reconciliation_job.py` | APScheduler entry point for reconciliation | `test_reconciliation.py` | `pytest tests/test_reconciliation.py` |
| `app/jobs/fraud_analysis_job.py` | APScheduler entry point for fraud analysis | `test_fraud.py` | `pytest tests/test_fraud.py` |
| `app/routers/users.py` | `POST /users`, `POST /users/{id}/wallets`, balance, statement, ask | Route tests | `pytest tests/` |
| `app/routers/wallets.py` | `POST /wallets/{id}/topup`, `POST /wallets/{id}/withdraw` | Route tests | `pytest tests/` |
| `app/routers/transfers.py` | `POST /transfers`, `GET /transfers/{id}` | Route tests | `pytest tests/` |
| `app/routers/admin.py` | Reconciliation run, transfer release | Route tests | `pytest tests/` |
| `scripts/seed.py` | 1 000 users, 2 000 wallets, 100 000 transfers | Manual smoke | `python scripts/seed.py` |
| `docs/schema.md` | Noun list, cardinality, ASCII ER diagram | — | — |
| `docs/isolation.md` | Two-session lab with commands and output | — | — |
| `README.md` | Architecture decisions, design Q&A, trade-offs, EXPLAIN ANALYZE notes | — | — |
| `tests/test_stampede.py` | 100 concurrent ₹10 transfers, 20 runs | Self-testing | `pytest tests/test_stampede.py` |
| `tests/test_idempotency.py` | 3 idempotency acceptance tests | Self-testing | `pytest tests/test_idempotency.py` |
| `tests/test_reconciliation.py` | Seed + corrupt + detect exactly 3 issues | Self-testing | `pytest tests/test_reconciliation.py` |
| `tests/test_fraud.py` | Fraud rule firing and hold behaviour | Self-testing | `pytest tests/test_fraud.py` |
| `tests/test_llm.py` | 10 Q&A pairs + prompt-injection test | Self-testing | `pytest tests/test_llm.py` |

**Current state:** Workspace is greenfield — only placeholder `.gitkeep` files exist. No files need reading before editing. All files are new creates.

**Build command:** `docker compose build`  
**Test command:** `docker compose run --rm api pytest tests/ -v`  
**Migration command:** `docker compose run --rm api alembic upgrade head`
