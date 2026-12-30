"""Store optional Copilot OAuth connector configuration.

Revision ID: 20261230_020000_copilot_oauth_config
Revises: 20261230_010000_provider_account_owner
Create Date: 2026-12-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261230_020000_copilot_oauth_config"
down_revision = "20261230_010000_provider_account_owner"
branch_labels = None
depends_on = None

_TABLE = "dashboard_settings"
_COLUMNS = ("copilot_oauth_client_id", "copilot_required_organization")


def _column_names() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def upgrade() -> None:
    existing = _column_names()
    with op.batch_alter_table(_TABLE) as batch_op:
        for name in _COLUMNS:
            if name not in existing:
                batch_op.add_column(sa.Column(name, sa.String(), nullable=True))


def downgrade() -> None:
    existing = _column_names()
    with op.batch_alter_table(_TABLE) as batch_op:
        for name in reversed(_COLUMNS):
            if name in existing:
                batch_op.drop_column(name)
