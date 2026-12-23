"""add provider_accounts store for upstream provider accounts

Revision ID: 20261220_050000_add_provider_accounts
Revises: 20261219_000000_scale_api_key_credit_counters
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "20261220_050000_add_provider_accounts"
down_revision = "20261219_000000_scale_api_key_credit_counters"
branch_labels = None
depends_on = None

_TABLE_NAME = "provider_accounts"
# Historical storage contract: the declared lifecycle values at this
# revision. The domain enum may grow in later revisions; never import mutable
# application constants here.
_STATE_VALUES = ("active", "paused", "reauth_required", "banned", "retired")


def _table_exists(connection: Connection, table_name: str) -> bool:
    return sa.inspect(connection).has_table(table_name)


def upgrade() -> None:
    bind = op.get_bind()
    if _table_exists(bind, _TABLE_NAME):
        return
    op.create_table(
        _TABLE_NAME,
        sa.Column("provider_key", sa.String(length=64), nullable=False),
        sa.Column("account_key", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("display_name", sa.String(), nullable=True),
        sa.Column("identity_subject", sa.String(), nullable=True),
        sa.Column("state", sa.String(length=32), nullable=False, server_default=sa.text("'active'")),
        sa.Column("access_token_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("refresh_token_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("id_token_encrypted", sa.LargeBinary(), nullable=True),
        sa.Column("last_refresh", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("provider_key", "account_key"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if _table_exists(bind, _TABLE_NAME):
        op.drop_table(_TABLE_NAME)
