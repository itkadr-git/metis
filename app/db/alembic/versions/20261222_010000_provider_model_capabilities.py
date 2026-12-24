"""add per-account model sync and capability tables

Revision ID: 20261222_010000_provider_model_capabilities
Revises: 20261220_080000_optional_provider_account_refresh_token
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "20261222_010000_provider_model_capabilities"
down_revision = "20261220_080000_optional_provider_account_refresh_token"
branch_labels = None
depends_on = None

_SYNC_TABLE = "provider_account_model_sync"
_CAPABILITIES_TABLE = "provider_account_model_capabilities"


def _table_exists(connection: Connection, table_name: str) -> bool:
    return sa.inspect(connection).has_table(table_name)


def upgrade() -> None:
    bind = op.get_bind()
    if not _table_exists(bind, _SYNC_TABLE):
        op.create_table(
            _SYNC_TABLE,
            sa.Column("provider_key", sa.String(length=64), nullable=False),
            sa.Column("account_key", sa.String(), nullable=False),
            sa.Column("attempt_id", sa.String(length=32), nullable=False),
            sa.Column("attempted_at", sa.DateTime(), nullable=False),
            sa.Column("status", sa.String(length=32), nullable=False),
            sa.Column("last_success_at", sa.DateTime(), nullable=True),
            sa.Column("grant_refreshed_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("provider_key", "account_key"),
            sa.ForeignKeyConstraint(
                ["provider_key", "account_key"],
                ["provider_accounts.provider_key", "provider_accounts.account_key"],
                ondelete="CASCADE",
            ),
        )
    if not _table_exists(bind, _CAPABILITIES_TABLE):
        op.create_table(
            _CAPABILITIES_TABLE,
            sa.Column("provider_key", sa.String(length=64), nullable=False),
            sa.Column("account_key", sa.String(), nullable=False),
            sa.Column("upstream_model", sa.String(length=255), nullable=False),
            sa.PrimaryKeyConstraint("provider_key", "account_key", "upstream_model"),
            sa.ForeignKeyConstraint(
                ["provider_key", "account_key"],
                ["provider_accounts.provider_key", "provider_accounts.account_key"],
                ondelete="CASCADE",
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if _table_exists(bind, _CAPABILITIES_TABLE):
        op.drop_table(_CAPABILITIES_TABLE)
    if _table_exists(bind, _SYNC_TABLE):
        op.drop_table(_SYNC_TABLE)
