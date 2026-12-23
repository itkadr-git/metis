"""add reviewed provider model source bindings

Revision ID: 20261222_020000_provider_model_source_bindings
Revises: 20261222_010000_provider_model_capabilities
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261222_020000_provider_model_source_bindings"
down_revision = "20261222_010000_provider_model_capabilities"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_model_source_bindings",
        sa.Column("provider_key", sa.String(length=64), nullable=False),
        sa.Column("source_id", sa.String(), nullable=True),
        sa.PrimaryKeyConstraint("provider_key"),
        sa.ForeignKeyConstraint(["source_id"], ["model_sources.id"], ondelete="SET NULL"),
    )


def downgrade() -> None:
    op.drop_table("provider_model_source_bindings")
