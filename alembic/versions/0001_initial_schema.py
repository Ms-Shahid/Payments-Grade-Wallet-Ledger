"""Initial schema: all 11 tables, indexes, and ledger immutability trigger.

Revision ID: 0001
Revises:
Create Date: 2024-01-01 00:00:00.000000
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ------------------------------------------------------------------ #
    # Sequences (BIGSERIAL equivalent via explicit sequences)             #
    # ------------------------------------------------------------------ #
    op.execute("CREATE SEQUENCE IF NOT EXISTS users_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS accounts_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS idempotency_keys_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS transfers_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS ledger_entries_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS audit_logs_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS risk_rules_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS risk_flags_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS job_locks_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS reconciliation_runs_id_seq")
    op.execute("CREATE SEQUENCE IF NOT EXISTS reconciliation_issues_id_seq")

    # ------------------------------------------------------------------ #
    # Tables                                                              #
    # ------------------------------------------------------------------ #
    op.execute(
        """
        CREATE TABLE users (
            id          BIGINT      NOT NULL DEFAULT nextval('users_id_seq') PRIMARY KEY,
            name        TEXT        NOT NULL,
            email       TEXT        NOT NULL,
            phone       TEXT        NOT NULL,
            kyc_status  TEXT        NOT NULL DEFAULT 'pending',
            created_at  TIMESTAMPTZ          DEFAULT now()
        )
        """
    )
    op.execute("CREATE UNIQUE INDEX uq_users_email ON users (email)")
    op.execute("CREATE UNIQUE INDEX uq_users_phone ON users (phone)")

    op.execute(
        """
        CREATE TABLE accounts (
            id              BIGINT      NOT NULL DEFAULT nextval('accounts_id_seq') PRIMARY KEY,
            user_id         BIGINT      REFERENCES users (id),
            account_type    TEXT        NOT NULL,
            name            TEXT        NOT NULL,
            currency        TEXT        NOT NULL DEFAULT 'INR',
            balance         BIGINT      NOT NULL DEFAULT 0,
            is_system       BOOLEAN     NOT NULL DEFAULT false,
            created_at      TIMESTAMPTZ          DEFAULT now()
        )
        """
    )
    op.execute(
        """
        ALTER TABLE accounts
            ADD CONSTRAINT ck_accounts_balance_non_negative
            CHECK (is_system OR balance >= 0)
        """
    )

    op.execute(
        """
        CREATE TABLE idempotency_keys (
            id              BIGINT      NOT NULL DEFAULT nextval('idempotency_keys_id_seq') PRIMARY KEY,
            user_id         BIGINT      NOT NULL REFERENCES users (id),
            key             TEXT        NOT NULL,
            request_hash    TEXT        NOT NULL,
            status          TEXT        NOT NULL DEFAULT 'processing',
            response_code   INT,
            response_body   JSONB,
            created_at      TIMESTAMPTZ          DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX uq_idempotency_keys_user_key
            ON idempotency_keys (user_id, key)
        """
    )

    op.execute(
        """
        CREATE TABLE transfers (
            id                      BIGINT      NOT NULL DEFAULT nextval('transfers_id_seq') PRIMARY KEY,
            source_account_id       BIGINT      NOT NULL REFERENCES accounts (id),
            destination_account_id  BIGINT      NOT NULL REFERENCES accounts (id),
            amount                  BIGINT      NOT NULL,
            transfer_type           TEXT        NOT NULL,
            status                  TEXT        NOT NULL DEFAULT 'pending',
            note                    TEXT,
            idempotency_key_id      BIGINT      REFERENCES idempotency_keys (id),
            created_at              TIMESTAMPTZ          DEFAULT now(),
            updated_at              TIMESTAMPTZ          DEFAULT now(),
            CONSTRAINT ck_transfers_amount_positive CHECK (amount > 0)
        )
        """
    )
    op.execute("CREATE INDEX idx_transfers_source_account_id ON transfers (source_account_id)")
    op.execute(
        "CREATE INDEX idx_transfers_destination_account_id ON transfers (destination_account_id)"
    )
    op.execute(
        "CREATE INDEX idx_transfers_created_at_id ON transfers (created_at DESC, id DESC)"
    )

    op.execute(
        """
        CREATE TABLE ledger_entries (
            id          BIGINT      NOT NULL DEFAULT nextval('ledger_entries_id_seq') PRIMARY KEY,
            transfer_id BIGINT      NOT NULL REFERENCES transfers (id),
            account_id  BIGINT      NOT NULL REFERENCES accounts (id),
            entry_type  TEXT        NOT NULL,
            amount      BIGINT      NOT NULL,
            created_at  TIMESTAMPTZ          DEFAULT now(),
            CONSTRAINT ck_ledger_entries_entry_type CHECK (entry_type IN ('debit', 'credit')),
            CONSTRAINT ck_ledger_entries_amount_positive CHECK (amount > 0)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX idx_ledger_entries_account_id_created_at
            ON ledger_entries (account_id, created_at DESC, id DESC)
        """
    )
    op.execute("CREATE INDEX idx_ledger_entries_transfer_id ON ledger_entries (transfer_id)")

    op.execute(
        """
        CREATE TABLE audit_logs (
            id          BIGINT      NOT NULL DEFAULT nextval('audit_logs_id_seq') PRIMARY KEY,
            transfer_id BIGINT      NOT NULL REFERENCES transfers (id),
            changed_by  TEXT        NOT NULL,
            old_status  TEXT,
            new_status  TEXT        NOT NULL,
            changed_at  TIMESTAMPTZ          DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX idx_audit_logs_transfer_id ON audit_logs (transfer_id)")

    op.execute(
        """
        CREATE TABLE risk_rules (
            id               BIGINT      NOT NULL DEFAULT nextval('risk_rules_id_seq') PRIMARY KEY,
            name             TEXT        NOT NULL,
            rule_type        TEXT        NOT NULL,
            threshold_amount BIGINT,
            threshold_count  INT,
            window_minutes   INT,
            action           TEXT        NOT NULL,
            is_active        BOOLEAN     NOT NULL DEFAULT true,
            created_at       TIMESTAMPTZ          DEFAULT now(),
            CONSTRAINT ck_risk_rules_action CHECK (action IN ('hold', 'flag'))
        )
        """
    )

    op.execute(
        """
        CREATE TABLE risk_flags (
            id              BIGINT      NOT NULL DEFAULT nextval('risk_flags_id_seq') PRIMARY KEY,
            transfer_id     BIGINT      NOT NULL REFERENCES transfers (id),
            rule_id         BIGINT      NOT NULL REFERENCES risk_rules (id),
            llm_explanation TEXT,
            llm_label       TEXT,
            flagged_at      TIMESTAMPTZ          DEFAULT now()
        )
        """
    )

    op.execute(
        """
        CREATE TABLE job_locks (
            id          BIGINT      NOT NULL DEFAULT nextval('job_locks_id_seq') PRIMARY KEY,
            job_name    TEXT        NOT NULL,
            locked_at   TIMESTAMPTZ,
            CONSTRAINT uq_job_locks_job_name UNIQUE (job_name)
        )
        """
    )

    op.execute(
        """
        CREATE TABLE reconciliation_runs (
            id              BIGINT      NOT NULL DEFAULT nextval('reconciliation_runs_id_seq') PRIMARY KEY,
            started_at      TIMESTAMPTZ NOT NULL,
            ended_at        TIMESTAMPTZ,
            status          TEXT        NOT NULL,
            total_issues    INT                  DEFAULT 0
        )
        """
    )

    op.execute(
        """
        CREATE TABLE reconciliation_issues (
            id              BIGINT      NOT NULL DEFAULT nextval('reconciliation_issues_id_seq') PRIMARY KEY,
            run_id          BIGINT      NOT NULL REFERENCES reconciliation_runs (id),
            check_name      TEXT        NOT NULL,
            entity_id       BIGINT,
            expected_value  TEXT,
            actual_value    TEXT,
            created_at      TIMESTAMPTZ          DEFAULT now()
        )
        """
    )

    # ------------------------------------------------------------------ #
    # Immutability trigger on ledger_entries                              #
    # ------------------------------------------------------------------ #
    op.execute(
        """
        CREATE OR REPLACE FUNCTION ledger_entries_immutable()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'ledger_entries are immutable';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER prevent_ledger_mutation
        BEFORE UPDATE OR DELETE ON ledger_entries
        FOR EACH ROW EXECUTE FUNCTION ledger_entries_immutable()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS prevent_ledger_mutation ON ledger_entries")
    op.execute("DROP FUNCTION IF EXISTS ledger_entries_immutable()")

    op.execute("DROP TABLE IF EXISTS reconciliation_issues")
    op.execute("DROP TABLE IF EXISTS reconciliation_runs")
    op.execute("DROP TABLE IF EXISTS job_locks")
    op.execute("DROP TABLE IF EXISTS risk_flags")
    op.execute("DROP TABLE IF EXISTS risk_rules")
    op.execute("DROP TABLE IF EXISTS audit_logs")
    op.execute("DROP TABLE IF EXISTS ledger_entries")
    op.execute("DROP TABLE IF EXISTS transfers")
    op.execute("DROP TABLE IF EXISTS idempotency_keys")
    op.execute("DROP TABLE IF EXISTS accounts")
    op.execute("DROP TABLE IF EXISTS users")

    op.execute("DROP SEQUENCE IF EXISTS reconciliation_issues_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS reconciliation_runs_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS job_locks_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS risk_flags_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS risk_rules_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS audit_logs_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS ledger_entries_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS transfers_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS idempotency_keys_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS accounts_id_seq")
    op.execute("DROP SEQUENCE IF EXISTS users_id_seq")
