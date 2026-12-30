"""Add cumulative Copilot session usage snapshots.

Revision ID: 20261230_040000_copilot_session_usage
Revises: 20261230_030000_copilot_sessions
Create Date: 2026-12-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261230_040000_copilot_session_usage"
down_revision = "20261230_030000_copilot_sessions"
branch_labels = None
depends_on = None

_TABLE = "copilot_sessions"
_COLUMNS = (
    ("input_tokens", sa.BigInteger()),
    ("output_tokens", sa.BigInteger()),
    ("cache_read_tokens", sa.BigInteger()),
    ("cache_write_tokens", sa.BigInteger()),
    ("premium_request_cost", sa.Float()),
    ("total_nano_aiu", sa.Float()),
    ("usage_recorded_at", sa.DateTime()),
)


def upgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    for name, column_type in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    existing = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(_TABLE)}
    with op.batch_alter_table(_TABLE) as batch:
        for name, _column_type in _COLUMNS:
            if name in existing:
                batch.drop_column(name)
