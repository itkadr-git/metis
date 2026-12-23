"""Add local Grok request attribution and usage origin.

Revision ID: 20261222_040000_grok_request_attribution
Revises: 20261222_030000_report_cache_coverage
Create Date: 2026-12-22
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op

revision = "20261222_040000_grok_request_attribution"
down_revision = "20261222_030000_report_cache_coverage"
branch_labels = None
depends_on = None

_INDEX = "uq_provider_accounts_request_log_ref"
_LOG_COLUMNS = ("provider_account_ref", "route_reason", "usage_origin")


def upgrade() -> None:
    op.add_column("provider_accounts", sa.Column("request_log_ref", sa.String(32), nullable=True))
    bind = op.get_bind()
    rows = (
        bind.execute(sa.text("SELECT account_key FROM provider_accounts WHERE provider_key = 'grok'")).scalars().all()
    )
    for account_key in rows:
        bind.execute(
            sa.text("""
                UPDATE provider_accounts SET request_log_ref = :ref
                WHERE provider_key = 'grok' AND account_key = :account_key
            """),
            {"ref": uuid.uuid4().hex, "account_key": account_key},
        )
    op.create_index(_INDEX, "provider_accounts", ["request_log_ref"], unique=True)
    for name in _LOG_COLUMNS:
        op.add_column("request_logs", sa.Column(name, sa.String(32), nullable=True))


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="provider_accounts")
    for name in reversed(_LOG_COLUMNS):
        op.drop_column("request_logs", name)
    op.drop_column("provider_accounts", "request_log_ref")
