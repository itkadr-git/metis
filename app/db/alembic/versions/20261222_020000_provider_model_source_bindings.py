"""add reviewed provider model source bindings

Revision ID: 20261222_020000_provider_model_source_bindings
Revises: 20261222_010000_provider_model_capabilities
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "20261222_020000_provider_model_source_bindings"
down_revision = "20261222_010000_provider_model_capabilities"
branch_labels = None
depends_on = None

_TABLE_NAME = "provider_model_source_bindings"


def _table_exists(connection: Connection, table_name: str) -> bool:
    return sa.inspect(connection).has_table(table_name)


def upgrade() -> None:
    if _table_exists(op.get_bind(), _TABLE_NAME):
        return
    op.create_table(
        _TABLE_NAME,
        sa.Column("provider_key", sa.String(length=64), nullable=False),
        sa.Column("source_id", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("provider_key"),
        sa.ForeignKeyConstraint(["source_id"], ["model_sources.id"], ondelete="SET NULL"),
    )


def downgrade() -> None:
    if _table_exists(op.get_bind(), _TABLE_NAME):
        op.drop_table(_TABLE_NAME)
