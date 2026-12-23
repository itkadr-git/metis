"""Preserve request cache measurements and their weighted report sample.

Revision ID: 20261222_030000_report_cache_coverage
Revises: 20261222_020000_provider_model_source_bindings
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261222_030000_report_cache_coverage"
down_revision = "20261222_020000_provider_model_source_bindings"
branch_labels = None
depends_on = None

_MEASURES = ("cache_usage_known_requests", "cache_sample_input_tokens", "cache_sample_cached_tokens")


def upgrade() -> None:
    op.add_column("request_logs", sa.Column("cache_reported", sa.Boolean(), nullable=True))
    # Pruned logs cannot reconstruct a measured denominator from old hourly totals.
    for name in _MEASURES:
        op.add_column(
            "request_report_hourly_rollups",
            sa.Column(name, sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        )


def downgrade() -> None:
    for name in reversed(_MEASURES):
        op.drop_column("request_report_hourly_rollups", name)
    op.drop_column("request_logs", "cache_reported")
