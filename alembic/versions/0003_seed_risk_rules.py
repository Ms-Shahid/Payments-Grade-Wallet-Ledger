"""Seed default risk_rules.

Revision ID: 0003
Revises: 0002
Create Date: 2024-01-01 00:00:02.000000
"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # (1) large_transfer — amount > ₹1 lakh (100 000 00 paise)
    # (2) velocity_check — more than 10 completed transfers in 60 minutes
    op.execute(
        """
        INSERT INTO risk_rules
            (name, rule_type, threshold_amount, threshold_count,
             window_minutes, action, is_active)
        VALUES
            ('large_transfer', 'amount_threshold', 10000000, NULL, NULL, 'hold', true),
            ('velocity_check', 'velocity',         NULL,     10,   60,   'flag', true)
        """
    )


def downgrade() -> None:
    op.execute(
        "DELETE FROM risk_rules WHERE name IN ('large_transfer', 'velocity_check')"
    )
