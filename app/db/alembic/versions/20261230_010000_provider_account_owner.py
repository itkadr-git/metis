"""Bind provider accounts to optional dashboard owners.

Revision ID: 20261230_010000_provider_account_owner
Revises: 20261224_010000_grok_billing_snapshots
Create Date: 2026-12-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261230_010000_provider_account_owner"
down_revision = "20261224_010000_grok_billing_snapshots"
branch_labels = None
depends_on = None

_TABLE = "provider_accounts"
_COLUMN = "owner_user_id"
_FOREIGN_KEY = "fk_provider_accounts_owner_user_id"
_INDEX = "ix_provider_accounts_owner_user_id"


def _column_names() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    if _COLUMN not in _column_names():
        with op.batch_alter_table(_TABLE) as batch_op:
            batch_op.add_column(
                sa.Column(
                    _COLUMN,
                    sa.String(),
                    sa.ForeignKey("dashboard_users.id", ondelete="SET NULL", name=_FOREIGN_KEY),
                    nullable=True,
                )
            )
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(_TABLE)}
    if _INDEX not in indexes:
        op.create_index(_INDEX, _TABLE, [_COLUMN])


def downgrade() -> None:
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(_TABLE)}
    if _INDEX in indexes:
        op.drop_index(_INDEX, table_name=_TABLE)
    if _COLUMN in _column_names():
        with op.batch_alter_table(_TABLE) as batch_op:
            batch_op.drop_column(_COLUMN)
