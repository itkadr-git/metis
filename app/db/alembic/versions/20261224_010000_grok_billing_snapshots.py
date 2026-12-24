"""Add normalized per-account Grok billing snapshots.

Revision ID: 20261224_010000_grok_billing_snapshots
Revises: 20261222_040000_grok_request_attribution
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261224_010000_grok_billing_snapshots"
down_revision = "20261222_040000_grok_request_attribution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_account_billing_snapshots",
        sa.Column("provider_key", sa.String(length=64), nullable=False),
        sa.Column("account_key", sa.String(), nullable=False),
        sa.Column("snapshot_json", sa.Text(), nullable=False),
        sa.Column("observed_at", sa.DateTime(), nullable=False),
        sa.Column("grant_refreshed_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("provider_key", "account_key"),
        sa.ForeignKeyConstraint(
            ["provider_key", "account_key"],
            ["provider_accounts.provider_key", "provider_accounts.account_key"],
            ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    op.drop_table("provider_account_billing_snapshots")
