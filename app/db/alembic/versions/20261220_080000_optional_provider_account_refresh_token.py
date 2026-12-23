"""make provider_accounts.refresh_token_encrypted nullable

Revision ID: 20261220_080000_optional_provider_account_refresh_token
Revises: 20261220_070000_add_provider_account_credential_metadata
Create Date: 2026-12-20

Profile-optional providers (Cursor API-key exchange, GitHub Copilot device
flow) mint no refresh token, so their store rows carry a NULL refresh column
instead of a sentinel ciphertext. Existing rows keep their ciphertext: there
is no value to backfill. The downgrade restores NOT NULL and relies on the
database to refuse the move while a NULL-refresh row exists -- deleting or
inventing credentials for stored accounts is never a migration's decision.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261220_080000_optional_provider_account_refresh_token"
down_revision = "20261220_070000_add_provider_account_credential_metadata"
branch_labels = None
depends_on = None

_TABLE_NAME = "provider_accounts"
_COLUMN_NAME = "refresh_token_encrypted"


def upgrade() -> None:
    # `batch_alter_table` is the project convention for column alters: a
    # native `ALTER COLUMN ... DROP NOT NULL` on PostgreSQL, a guarded table
    # recreate on SQLite.
    with op.batch_alter_table(_TABLE_NAME) as batch_op:
        batch_op.alter_column(_COLUMN_NAME, existing_type=sa.LargeBinary(), nullable=True)


def downgrade() -> None:
    with op.batch_alter_table(_TABLE_NAME) as batch_op:
        batch_op.alter_column(_COLUMN_NAME, existing_type=sa.LargeBinary(), nullable=False)
