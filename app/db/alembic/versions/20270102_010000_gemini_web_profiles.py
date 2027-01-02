"""Store local Gemini Web profile metadata separately from provider grants.

Revision ID: 20270102_010000_gemini_web_profiles
Revises: 20261230_040000_copilot_session_usage
Create Date: 2027-01-02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20270102_010000_gemini_web_profiles"
down_revision = "20261230_040000_copilot_session_usage"
branch_labels = None
depends_on = None

_TABLE = "gemini_web_profiles"


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE):
        return
    op.create_table(
        _TABLE,
        sa.Column("number", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("company_id", sa.String(36), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("imported_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("number BETWEEN 1 AND 2147483647", name="ck_gemini_web_profile_number"),
        sa.UniqueConstraint("email", name="uq_gemini_web_profile_email"),
    )


def downgrade() -> None:
    conn = op.get_bind()
    if not sa.inspect(conn).has_table(_TABLE):
        return
    if conn.dialect.name == "postgresql":
        conn.execute(sa.text("LOCK TABLE gemini_web_profiles IN ACCESS EXCLUSIVE MODE"))
    else:
        conn.execute(sa.text("UPDATE gemini_web_profiles SET number = number WHERE 1 = 0"))
    if conn.scalar(sa.text("SELECT 1 FROM gemini_web_profiles LIMIT 1")):
        raise RuntimeError("Downgrade would discard imported Gemini Web profiles.")
    op.drop_table(_TABLE)
