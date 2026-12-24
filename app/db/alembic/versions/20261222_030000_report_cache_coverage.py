"""Preserve request cache measurements and their weighted report sample.

Revision ID: 20261222_030000_report_cache_coverage
Revises: 20261222_020000_provider_model_source_bindings
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "20261222_030000_report_cache_coverage"
down_revision = "20261222_020000_provider_model_source_bindings"
branch_labels = None
depends_on = None

_MEASURES = ("cache_usage_known_requests", "cache_sample_input_tokens", "cache_sample_cached_tokens")


def _column_names(connection: Connection, table_name: str) -> set[str]:
    return {column["name"] for column in sa.inspect(connection).get_columns(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    if "cache_reported" not in _column_names(bind, "request_logs"):
        op.add_column("request_logs", sa.Column("cache_reported", sa.Boolean(), nullable=True))
    hourly_columns = _column_names(bind, "request_report_hourly_rollups")
    for name in _MEASURES:
        if name not in hourly_columns:
            op.add_column(
                "request_report_hourly_rollups",
                sa.Column(name, sa.BigInteger(), nullable=False, server_default=sa.text("0")),
            )


def downgrade() -> None:
    bind = op.get_bind()
    hourly_columns = _column_names(bind, "request_report_hourly_rollups")
    for name in reversed(_MEASURES):
        if name in hourly_columns:
            op.drop_column("request_report_hourly_rollups", name)
    if "cache_reported" in _column_names(bind, "request_logs"):
        op.drop_column("request_logs", "cache_reported")
