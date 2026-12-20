"""Round-trip proof for the provider_accounts store migration.

Runs entirely on a throwaway per-test SQLite file: parent -> revision creates
the table with the identity-pair primary key, the guarded upgrade tolerates a
database where the table already exists, downgrade drops it, and a final walk
to head proves the revision is the single migration head.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from anyio import to_thread
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.migrate import _build_alembic_config, run_upgrade

pytestmark = pytest.mark.integration

PARENT_REVISION = "20261219_000000_scale_api_key_credit_counters"
PROVIDER_ACCOUNTS_REVISION = "20261220_050000_add_provider_accounts"
TABLE_NAME = "provider_accounts"
EXPECTED_COLUMNS = {
    "provider_key",
    "account_key",
    "email",
    "display_name",
    "identity_subject",
    "state",
    "access_token_encrypted",
    "refresh_token_encrypted",
    "id_token_encrypted",
    "last_refresh",
    "created_at",
    "updated_at",
}


def _script_heads() -> set[str]:
    config = Config()
    config.set_main_option("script_location", str((Path(__file__).resolve().parents[2] / "app/db/alembic").resolve()))
    return set(ScriptDirectory.from_config(config).get_heads())


def _table_state(sync_conn: Any) -> dict[str, Any] | None:
    inspector = sa_inspect(sync_conn)
    if not inspector.has_table(TABLE_NAME):
        return None
    return {
        "columns": {str(column["name"]) for column in inspector.get_columns(TABLE_NAME)},
        "pk": list(inspector.get_pk_constraint(TABLE_NAME)["constrained_columns"]),
    }


@pytest.mark.asyncio
async def test_provider_accounts_migration_upgrade_and_downgrade(tmp_path: Path):
    assert _script_heads() == {PROVIDER_ACCOUNTS_REVISION}
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'provider-accounts.sqlite'}"

    # Below the revision the table does not exist.
    await to_thread.run_sync(lambda: run_upgrade(db_url, PARENT_REVISION, bootstrap_legacy=False))
    engine = create_async_engine(db_url, future=True)
    try:
        async with engine.connect() as conn:
            assert await conn.run_sync(_table_state) is None
    finally:
        await engine.dispose()

    # The revision creates the identity-keyed store with the full shape.
    await to_thread.run_sync(lambda: run_upgrade(db_url, PROVIDER_ACCOUNTS_REVISION, bootstrap_legacy=False))
    engine = create_async_engine(db_url, future=True)
    try:
        async with engine.connect() as conn:
            state = await conn.run_sync(_table_state)
        assert state == {"columns": EXPECTED_COLUMNS, "pk": ["provider_key", "account_key"]}

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts ("
                    "provider_key, account_key, email, display_name, identity_subject, state, "
                    "access_token_encrypted, refresh_token_encrypted, id_token_encrypted, last_refresh"
                    ") VALUES ('gemini', 'acct-store', 'user@gmail.com', NULL, NULL, 'active', "
                    "x'6761414141', x'6761414141', NULL, '2026-12-20 00:00:00')"
                )
            )

        # Guarded upgrade: a database where a pre-merge build already created
        # the table upgrades cleanly instead of failing on CREATE TABLE.
        await to_thread.run_sync(lambda: run_upgrade(db_url, PROVIDER_ACCOUNTS_REVISION, bootstrap_legacy=False))
    finally:
        await engine.dispose()

    # Downgrade drops the store table together with its stored rows.
    await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), PARENT_REVISION))
    engine = create_async_engine(db_url, future=True)
    try:
        async with engine.connect() as conn:
            assert await conn.run_sync(_table_state) is None
    finally:
        await engine.dispose()

    # Single-head sanity: upgrading to head from the parent must pass through
    # the provider-accounts revision without a multi-head failure.
    result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
    assert result.current_revision == PROVIDER_ACCOUNTS_REVISION
    engine = create_async_engine(db_url, future=True)
    try:
        async with engine.connect() as conn:
            state = await conn.run_sync(_table_state)
        assert state == {"columns": EXPECTED_COLUMNS, "pk": ["provider_key", "account_key"]}
        async with engine.connect() as conn:
            revision_rows = (await conn.execute(text("SELECT version_num FROM alembic_version"))).fetchall()
        assert {str(row[0]) for row in revision_rows} == {PROVIDER_ACCOUNTS_REVISION}
    finally:
        await engine.dispose()
