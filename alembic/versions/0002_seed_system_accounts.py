"""Seed system accounts and job_locks rows.

Revision ID: 0002
Revises: 0001
Create Date: 2024-01-01 00:00:01.000000
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Three system accounts (user_id NULL, is_system true, balance 0 INR)
    op.execute(
        """
        INSERT INTO accounts (account_type, name, currency, balance, is_system)
        VALUES
            ('system', 'Cash In',     'INR', 0, true),
            ('system', 'Cash Out',    'INR', 0, true),
            ('system', 'Fee Revenue', 'INR', 0, true)
        """
    )

    # One row per background job
    op.execute(
        """
        INSERT INTO job_locks (job_name)
        VALUES
            ('reconciliation_job'),
            ('fraud_analysis_job')
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM job_locks WHERE job_name IN ('reconciliation_job', 'fraud_analysis_job')")
    op.execute("DELETE FROM accounts WHERE is_system = true")
