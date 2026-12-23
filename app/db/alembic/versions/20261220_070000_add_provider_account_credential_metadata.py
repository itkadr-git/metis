"""add optional access expiry and provider project to provider_accounts

Revision ID: 20261220_070000_add_provider_account_credential_metadata
Revises: 20261220_060000_add_provider_activations
Create Date: 2026-12-20
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "20261220_070000_add_provider_account_credential_metadata"
down_revision = "20261220_060000_add_provider_activations"
branch_labels = None
depends_on = None

_TABLE_NAME = "provider_accounts"
_COLUMNS = (
    ("access_expires_at", sa.DateTime()),
    ("provider_project_id", sa.String()),
)


def _existing_columns(connection: Connection) -> set[str]:
    if not sa.inspect(connection).has_table(_TABLE_NAME):
        return set()
    return {column["name"] for column in sa.inspect(connection).get_columns(_TABLE_NAME)}


def upgrade() -> None:
    existing = _existing_columns(op.get_bind())
    for name, column_type in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE_NAME, sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    existing = _existing_columns(op.get_bind())
    for name, _column_type in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE_NAME, name)
