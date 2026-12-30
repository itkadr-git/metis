"""Add owner-scoped Copilot SDK sessions.

Revision ID: 20261230_030000_copilot_sessions
Revises: 20261230_020000_copilot_oauth_config
Create Date: 2026-12-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261230_030000_copilot_sessions"
down_revision = "20261230_020000_copilot_oauth_config"
branch_labels = None
depends_on = None

_TABLE = "copilot_sessions"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider_key", sa.String(length=64), nullable=False),
        sa.Column("account_key", sa.String(), nullable=False),
        sa.Column("owner_user_id", sa.String(length=36), nullable=True),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("turn_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["provider_key", "account_key"],
            ["provider_accounts.provider_key", "provider_accounts.account_key"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["dashboard_users.id"], ondelete="SET NULL"),
        sa.Index("ix_copilot_sessions_owner_user_id", "owner_user_id"),
        sa.Index("ix_copilot_sessions_last_used_at", "last_used_at"),
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        op.drop_table(_TABLE)
