"""add provider_activations store for per-account activation programs

Revision ID: 20261220_060000_add_provider_activations
Revises: 20261220_050000_add_provider_accounts
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "20261220_060000_add_provider_activations"
down_revision = "20261220_050000_add_provider_accounts"
branch_labels = None
depends_on = None

_TABLE_NAME = "provider_activations"
_PARENT_TABLE = "provider_accounts"
# Historical storage contract: the declared activation values at this
# revision. The domain enum may grow in later revisions; never import mutable
# application constants here.
_STATE_VALUES = ("not_activated", "pending", "activated", "failed", "revoked")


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
        sa.Column("program", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False, server_default=sa.text("'not_activated'")),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("provider_key", "account_key", "program"),
        sa.ForeignKeyConstraint(
            ["provider_key", "account_key"],
            [f"{_PARENT_TABLE}.provider_key", f"{_PARENT_TABLE}.account_key"],
            ondelete="CASCADE",
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if _table_exists(bind, _TABLE_NAME):
        op.drop_table(_TABLE_NAME)
