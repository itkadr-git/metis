"""Add local Grok request attribution and usage origin.

Revision ID: 20261222_040000_grok_request_attribution
Revises: 20261222_030000_report_cache_coverage
Create Date: 2026-12-22
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision = "20261222_040000_grok_request_attribution"
down_revision = "20261222_030000_report_cache_coverage"
branch_labels = None
depends_on = None

_INDEX = "uq_provider_accounts_request_log_ref"
_LOG_COLUMNS = ("provider_account_ref", "route_reason", "usage_origin")


def _column_names(connection: Connection, table_name: str) -> set[str]:
    return {column["name"] for column in sa.inspect(connection).get_columns(table_name)}


def upgrade() -> None:
    bind = op.get_bind()
    if "request_log_ref" not in _column_names(bind, "provider_accounts"):
        op.add_column("provider_accounts", sa.Column("request_log_ref", sa.String(32), nullable=True))
    rows = (
        bind.execute(
            sa.text("SELECT account_key FROM provider_accounts WHERE provider_key = 'grok' AND request_log_ref IS NULL")
        )
        .scalars()
        .all()
    )
    for account_key in rows:
        bind.execute(
            sa.text("""
                UPDATE provider_accounts SET request_log_ref = :ref
                WHERE provider_key = 'grok' AND account_key = :account_key AND request_log_ref IS NULL
            """),
            {"ref": uuid.uuid4().hex, "account_key": account_key},
        )
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("provider_accounts")}
    if _INDEX not in indexes:
        op.create_index(_INDEX, "provider_accounts", ["request_log_ref"], unique=True)
    log_columns = _column_names(bind, "request_logs")
    for name in _LOG_COLUMNS:
        if name not in log_columns:
            op.add_column("request_logs", sa.Column(name, sa.String(32), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("provider_accounts")}
    if _INDEX in indexes:
        op.drop_index(_INDEX, table_name="provider_accounts")
    log_columns = _column_names(bind, "request_logs")
    for name in reversed(_LOG_COLUMNS):
        if name in log_columns:
            op.drop_column("request_logs", name)
    if "request_log_ref" in _column_names(bind, "provider_accounts"):
        op.drop_column("provider_accounts", "request_log_ref")
