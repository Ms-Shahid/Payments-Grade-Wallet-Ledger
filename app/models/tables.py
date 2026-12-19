from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    ForeignKey,
    Integer,
    MetaData,
    Table,
    Text,
    TIMESTAMP,
    CheckConstraint,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

users = Table(
    "users",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("name", Text, nullable=False),
    Column("email", Text, nullable=False, unique=True),
    Column("phone", Text, nullable=False, unique=True),
    Column("kyc_status", Text, nullable=False, server_default="pending"),
    Column("created_at", TIMESTAMP(timezone=True), server_default=text("now()")),
)

accounts = Table(
    "accounts",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", BigInteger, ForeignKey("users.id"), nullable=True),
    Column("account_type", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("currency", Text, nullable=False, server_default="INR"),
    Column("balance", BigInteger, nullable=False, server_default="0"),
    Column("is_system", Boolean, nullable=False, server_default="false"),
    Column("created_at", TIMESTAMP(timezone=True), server_default=text("now()")),
    # Balance >= 0 only for non-system accounts
    CheckConstraint("is_system OR balance >= 0", name="ck_accounts_balance_non_negative"),
)

idempotency_keys = Table(
    "idempotency_keys",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", BigInteger, ForeignKey("users.id"), nullable=False),
    Column("key", Text, nullable=False),
    Column("request_hash", Text, nullable=False),
    Column("status", Text, nullable=False, server_default="processing"),
    Column("response_code", Integer, nullable=True),
    Column("response_body", JSONB, nullable=True),
    Column("created_at", TIMESTAMP(timezone=True), server_default=text("now()")),
    UniqueConstraint("user_id", "key", name="uq_idempotency_keys_user_key"),
)

transfers = Table(
    "transfers",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("source_account_id", BigInteger, ForeignKey("accounts.id"), nullable=False),
    Column("destination_account_id", BigInteger, ForeignKey("accounts.id"), nullable=False),
    Column("amount", BigInteger, nullable=False),
    Column("transfer_type", Text, nullable=False),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("note", Text, nullable=True),
    Column(
        "idempotency_key_id",
        BigInteger,
        ForeignKey("idempotency_keys.id"),
        nullable=True,
    ),
    Column("created_at", TIMESTAMP(timezone=True), server_default=text("now()")),
    Column("updated_at", TIMESTAMP(timezone=True), server_default=text("now()")),
    CheckConstraint("amount > 0", name="ck_transfers_amount_positive"),
)

ledger_entries = Table(
    "ledger_entries",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("transfer_id", BigInteger, ForeignKey("transfers.id"), nullable=False),
    Column("account_id", BigInteger, ForeignKey("accounts.id"), nullable=False),
    Column("entry_type", Text, nullable=False),
    Column("amount", BigInteger, nullable=False),
    Column("created_at", TIMESTAMP(timezone=True), server_default=text("now()")),
    CheckConstraint("entry_type IN ('debit', 'credit')", name="ck_ledger_entries_entry_type"),
    CheckConstraint("amount > 0", name="ck_ledger_entries_amount_positive"),
)

audit_logs = Table(
    "audit_logs",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("transfer_id", BigInteger, ForeignKey("transfers.id"), nullable=False),
    Column("changed_by", Text, nullable=False),
    Column("old_status", Text, nullable=True),
    Column("new_status", Text, nullable=False),
    Column("changed_at", TIMESTAMP(timezone=True), server_default=text("now()")),
)

risk_rules = Table(
    "risk_rules",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("name", Text, nullable=False),
    Column("rule_type", Text, nullable=False),
    Column("threshold_amount", BigInteger, nullable=True),
    Column("threshold_count", Integer, nullable=True),
    Column("window_minutes", Integer, nullable=True),
    Column("action", Text, nullable=False),
    Column("is_active", Boolean, nullable=False, server_default="true"),
    Column("created_at", TIMESTAMP(timezone=True), server_default=text("now()")),
    CheckConstraint("action IN ('hold', 'flag')", name="ck_risk_rules_action"),
)

risk_flags = Table(
    "risk_flags",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("transfer_id", BigInteger, ForeignKey("transfers.id"), nullable=False),
    Column("rule_id", BigInteger, ForeignKey("risk_rules.id"), nullable=False),
    Column("llm_explanation", Text, nullable=True),
    Column("llm_label", Text, nullable=True),
    Column("flagged_at", TIMESTAMP(timezone=True), server_default=text("now()")),
)

job_locks = Table(
    "job_locks",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("job_name", Text, nullable=False, unique=True),
    Column("locked_at", TIMESTAMP(timezone=True), nullable=True),
)

reconciliation_runs = Table(
    "reconciliation_runs",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column("started_at", TIMESTAMP(timezone=True), nullable=False),
    Column("ended_at", TIMESTAMP(timezone=True), nullable=True),
    Column("status", Text, nullable=False),
    Column("total_issues", Integer, server_default="0"),
)

reconciliation_issues = Table(
    "reconciliation_issues",
    metadata,
    Column("id", BigInteger, primary_key=True),
    Column(
        "run_id",
        BigInteger,
        ForeignKey("reconciliation_runs.id"),
        nullable=False,
    ),
    Column("check_name", Text, nullable=False),
    Column("entity_id", BigInteger, nullable=True),
    Column("expected_value", Text, nullable=True),
    Column("actual_value", Text, nullable=True),
    Column("created_at", TIMESTAMP(timezone=True), server_default=text("now()")),
)
