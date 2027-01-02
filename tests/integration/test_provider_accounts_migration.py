"""Provider-account migration round trips on throwaway per-test SQLite files."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from anyio import to_thread
from sqlalchemy import MetaData, Table, event, text
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.db.migrate import _build_alembic_config, run_upgrade
from app.db.models import ProviderAccountBillingSnapshot, ProviderAccountModelCapability, ProviderAccountModelSync

pytestmark = pytest.mark.integration

PARENT_REVISION = "20261219_000000_scale_api_key_credit_counters"
PROVIDER_ACCOUNTS_REVISION = "20261220_050000_add_provider_accounts"
PROVIDER_ACTIVATIONS_REVISION = "20261220_060000_add_provider_activations"
CREDENTIAL_METADATA_REVISION = "20261220_070000_add_provider_account_credential_metadata"
OPTIONAL_REFRESH_REVISION = "20261220_080000_optional_provider_account_refresh_token"
MODEL_CAPABILITIES_REVISION = "20261222_010000_provider_model_capabilities"
ATTRIBUTION_REVISION = "20261222_040000_grok_request_attribution"
BILLING_SNAPSHOTS_REVISION = "20261224_010000_grok_billing_snapshots"
OWNER_REVISION = "20261230_010000_provider_account_owner"
COPILOT_OAUTH_REVISION = "20261230_020000_copilot_oauth_config"
COPILOT_SESSIONS_REVISION = "20261230_030000_copilot_sessions"
COPILOT_USAGE_REVISION = "20261230_040000_copilot_session_usage"
GEMINI_WEB_REVISION = "20270102_010000_gemini_web_profiles"
CURRENT_HEAD = GEMINI_WEB_REVISION
COPILOT_USAGE_COLUMNS = {
    "input_tokens",
    "output_tokens",
    "cache_read_tokens",
    "cache_write_tokens",
    "premium_request_cost",
    "total_nano_aiu",
    "usage_recorded_at",
}
TABLE_NAME = "provider_accounts"
ACTIVATIONS_TABLE_NAME = "provider_activations"
PRE_ATTRIBUTION_COLUMNS = {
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
    "access_expires_at",
    "provider_project_id",
    "created_at",
    "updated_at",
}
BASE_PROVIDER_ACCOUNT_COLUMNS = PRE_ATTRIBUTION_COLUMNS - {"access_expires_at", "provider_project_id"}
EXPECTED_COLUMNS = PRE_ATTRIBUTION_COLUMNS | {"request_log_ref", "owner_user_id"}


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
    assert _script_heads() == {CURRENT_HEAD}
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
        assert state == {"columns": BASE_PROVIDER_ACCOUNT_COLUMNS, "pk": ["provider_key", "account_key"]}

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
    assert result.current_revision == CURRENT_HEAD
    engine = create_async_engine(db_url, future=True)
    try:
        async with engine.connect() as conn:
            state = await conn.run_sync(_table_state)
        assert state == {"columns": EXPECTED_COLUMNS, "pk": ["provider_key", "account_key"]}
        async with engine.connect() as conn:
            revision_rows = (await conn.execute(text("SELECT version_num FROM alembic_version"))).fetchall()
        assert {str(row[0]) for row in revision_rows} == {CURRENT_HEAD}
    finally:
        await engine.dispose()


ACTIVATION_COLUMNS = {
    "provider_key",
    "account_key",
    "program",
    "state",
    "created_at",
    "updated_at",
}


def _activation_table_state(sync_conn: Any) -> dict[str, Any] | None:
    inspector = sa_inspect(sync_conn)
    if not inspector.has_table(ACTIVATIONS_TABLE_NAME):
        return None
    foreign_keys = inspector.get_foreign_keys(ACTIVATIONS_TABLE_NAME)
    assert len(foreign_keys) == 1
    return {
        "columns": {str(column["name"]) for column in inspector.get_columns(ACTIVATIONS_TABLE_NAME)},
        "pk": list(inspector.get_pk_constraint(ACTIVATIONS_TABLE_NAME)["constrained_columns"]),
        "fk": {
            "referred_table": foreign_keys[0]["referred_table"],
            "constrained": sorted(foreign_keys[0]["constrained_columns"]),
            # SQLite reflection does not expose the ON DELETE action; the DDL
            # check and the cascade delete below prove it.
            "ddl_has_cascade": True,
        },
    }


def _fk_enforcing_engine(db_url: str):
    """A test engine with SQLite foreign keys on, mirroring the app engine.

    SQLite enforces foreign keys per connection only after ``PRAGMA
    foreign_keys=ON``; ``app.db.session`` sets it for the application engine,
    and the cascade proof below needs the same posture.
    """

    engine = create_async_engine(db_url, future=True)

    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record) -> None:  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


@pytest.mark.asyncio
async def test_provider_activations_migration_upgrade_downgrade_and_cascade(tmp_path: Path):
    assert _script_heads() == {CURRENT_HEAD}
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'provider-activations.sqlite'}"

    # Below the revision the table does not exist.
    await to_thread.run_sync(lambda: run_upgrade(db_url, PROVIDER_ACCOUNTS_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.connect() as conn:
            assert await conn.run_sync(_activation_table_state) is None
    finally:
        await engine.dispose()

    # The revision creates the triple-keyed store under the account identity.
    await to_thread.run_sync(lambda: run_upgrade(db_url, PROVIDER_ACTIVATIONS_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.connect() as conn:
            state = await conn.run_sync(_activation_table_state)
        assert state == {
            "columns": ACTIVATION_COLUMNS,
            "pk": ["provider_key", "account_key", "program"],
            "fk": {
                "referred_table": "provider_accounts",
                "constrained": ["account_key", "provider_key"],
                "ddl_has_cascade": True,
            },
        }

        async with engine.connect() as conn:
            ddl = (
                await conn.execute(text("SELECT sql FROM sqlite_master WHERE name = 'provider_activations'"))
            ).scalar_one()
        assert "ON DELETE CASCADE" in str(ddl)

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts ("
                    "provider_key, account_key, email, display_name, identity_subject, state, "
                    "access_token_encrypted, refresh_token_encrypted, id_token_encrypted, last_refresh"
                    ") VALUES ('antigravity', 'acct-cascade', NULL, NULL, NULL, 'active', "
                    "x'6761414141', x'6761414141', NULL, '2026-12-20 00:00:00')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO provider_activations (provider_key, account_key, program, state) "
                    "VALUES ('antigravity', 'acct-cascade', 'antigravity_promo', 'activated')"
                )
            )

        # Guarded upgrade: a database where a pre-merge build already created
        # the table upgrades cleanly instead of failing on CREATE TABLE.
        await to_thread.run_sync(lambda: run_upgrade(db_url, PROVIDER_ACTIVATIONS_REVISION, bootstrap_legacy=False))

        # Deleting the parent account row cascades to its activation row.
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM provider_accounts WHERE account_key = 'acct-cascade'"))
            remaining = (await conn.execute(text("SELECT COUNT(*) FROM provider_activations"))).scalar_one()
        assert remaining == 0
    finally:
        await engine.dispose()

    # Downgrade drops the activation store while keeping the parent table.
    await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), PROVIDER_ACCOUNTS_REVISION))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.connect() as conn:
            assert await conn.run_sync(_activation_table_state) is None
            parent_state = await conn.run_sync(_table_state)
        assert parent_state is not None
    finally:
        await engine.dispose()

    # Single-head sanity: upgrading to head from the parent revision passes
    # through both provider revisions without a multi-head failure.
    result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
    assert result.current_revision == CURRENT_HEAD
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.connect() as conn:
            state = await conn.run_sync(_activation_table_state)
        assert state is not None and state["pk"] == ["provider_key", "account_key", "program"]
        async with engine.connect() as conn:
            revision_rows = (await conn.execute(text("SELECT version_num FROM alembic_version"))).fetchall()
        assert {str(row[0]) for row in revision_rows} == {CURRENT_HEAD}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_credential_metadata_migration_preserves_existing_accounts(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'provider-credential-metadata.sqlite'}"
    await to_thread.run_sync(lambda: run_upgrade(db_url, PROVIDER_ACTIVATIONS_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts "
                    "(provider_key, account_key, state, access_token_encrypted, refresh_token_encrypted, last_refresh) "
                    "VALUES ('grok', 'existing', 'active', :access, :refresh, '2026-12-20 00:00:00')"
                ),
                {"access": b"cipher-a", "refresh": b"cipher-r"},
            )
        await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT access_expires_at, provider_project_id FROM provider_accounts "
                        "WHERE account_key='existing'"
                    )
                )
            ).one()
            columns = {
                column["name"] for column in await conn.run_sync(lambda sync: sa_inspect(sync).get_columns(TABLE_NAME))
            }
        assert (row.access_expires_at, row.provider_project_id) == (None, None)
        assert {"access_expires_at", "provider_project_id"} <= columns

        await to_thread.run_sync(
            lambda: command.downgrade(_build_alembic_config(db_url), PROVIDER_ACTIVATIONS_REVISION)
        )
        async with engine.connect() as conn:
            columns = {
                column["name"] for column in await conn.run_sync(lambda sync: sa_inspect(sync).get_columns(TABLE_NAME))
            }
            count = (await conn.execute(text("SELECT COUNT(*) FROM provider_accounts"))).scalar_one()
        assert not {"access_expires_at", "provider_project_id"} & columns
        assert count == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_optional_refresh_token_migration_preserves_rows_and_round_trips(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'provider-optional-refresh.sqlite'}"
    await to_thread.run_sync(lambda: run_upgrade(db_url, CREDENTIAL_METADATA_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts "
                    "(provider_key, account_key, state, access_token_encrypted, refresh_token_encrypted, last_refresh) "
                    "VALUES ('gemini', 'legacy-row', 'active', :access, :refresh, '2026-12-20 00:00:00')"
                ),
                {"access": b"cipher-a", "refresh": b"cipher-r"},
            )
        await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        async with engine.connect() as conn:
            columns = {
                column["name"]: column
                for column in await conn.run_sync(lambda sync: sa_inspect(sync).get_columns(TABLE_NAME))
            }
        assert columns["refresh_token_encrypted"]["nullable"] is True

        # A profile-optional row stores a NULL refresh at head; the legacy
        # row's ciphertext is untouched by the upgrade.
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts "
                    "(provider_key, account_key, state, access_token_encrypted, refresh_token_encrypted, last_refresh) "
                    "VALUES ('cursor', 'optional-row', 'active', :access, NULL, '2026-12-20 00:00:00')"
                ),
                {"access": b"cipher-c"},
            )
            rows = (
                await conn.execute(text("SELECT account_key, refresh_token_encrypted FROM provider_accounts"))
            ).fetchall()
        assert sorted(rows) == [("legacy-row", b"cipher-r"), ("optional-row", None)]
    finally:
        await engine.dispose()

    # The downgrade refuses the move while a NULL-refresh row exists: the
    # database enforces NOT NULL instead of the migration deleting or
    # inventing credential values. A failed SQLite batch recreate leaves its
    # temp table behind, so the recovery below drops it before retrying --
    # the documented manual step for an interrupted batch migration.
    with pytest.raises(IntegrityError):
        await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), CREDENTIAL_METADATA_REVISION))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("DROP TABLE IF EXISTS _alembic_tmp_provider_accounts"))
    finally:
        await engine.dispose()

    # Giving the optional row a refresh value lets the downgrade land and
    # restore NOT NULL without touching the legacy ciphertext.
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE provider_accounts SET refresh_token_encrypted = :refresh WHERE account_key = 'optional-row'"
                ),
                {"refresh": b"cipher-o"},
            )
        await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), CREDENTIAL_METADATA_REVISION))
        async with engine.connect() as conn:
            columns = {
                column["name"]: column
                for column in await conn.run_sync(lambda sync: sa_inspect(sync).get_columns(TABLE_NAME))
            }
            rows = (
                await conn.execute(text("SELECT account_key, refresh_token_encrypted FROM provider_accounts"))
            ).fetchall()
        assert columns["refresh_token_encrypted"]["nullable"] is False
        assert sorted(rows) == [("legacy-row", b"cipher-r"), ("optional-row", b"cipher-o")]
    finally:
        await engine.dispose()

    # The revision stays the single head and re-upgrades cleanly.
    result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
    assert result.current_revision == CURRENT_HEAD
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.connect() as conn:
            revision_rows = (await conn.execute(text("SELECT version_num FROM alembic_version"))).fetchall()
        assert {str(row[0]) for row in revision_rows} == {CURRENT_HEAD}
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_provider_model_capabilities_migration_round_trip_and_scoped_cascade(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'provider-model-capabilities.sqlite'}"
    await to_thread.run_sync(lambda: run_upgrade(db_url, OPTIONAL_REFRESH_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    sync = ProviderAccountModelSync.__table__
    capabilities = ProviderAccountModelCapability.__table__
    assert isinstance(sync, Table) and isinstance(capabilities, Table)
    removed = ("grok", "shared")
    retained = [("gemini", "shared"), ("grok", "other")]
    attempted_at = datetime(2026, 12, 22, 1)
    tables = (sync, capabilities)

    try:
        async with engine.begin() as conn:
            accounts = await conn.run_sync(lambda db: Table(TABLE_NAME, MetaData(), autoload_with=db))
            assert set(accounts.c.keys()) == PRE_ATTRIBUTION_COLUMNS
            for table in tables:
                assert not await conn.run_sync(lambda db: sa_inspect(db).has_table(table.name))
            await conn.execute(
                accounts.insert(),
                [
                    {
                        "provider_key": provider_key,
                        "account_key": account_key,
                        "access_token_encrypted": b"fixture",
                        "last_refresh": attempted_at,
                    }
                    for provider_key, account_key in [removed, *retained]
                ],
            )
            original_accounts = (await conn.execute(accounts.select().order_by(*accounts.primary_key.columns))).all()

        result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        assert result.current_revision == CURRENT_HEAD
        async with engine.begin() as conn:
            assert (await conn.execute(accounts.select().order_by(*accounts.primary_key.columns))).all() == (
                original_accounts
            )
            for table in tables:
                assert (await conn.execute(table.select())).all() == []
            for index, (provider_key, account_key) in enumerate([removed, *retained]):
                await conn.execute(
                    sync.insert().values(
                        provider_key=provider_key,
                        account_key=account_key,
                        attempt_id=f"attempt-{index}",
                        attempted_at=attempted_at,
                        status="succeeded",
                        last_success_at=attempted_at,
                    )
                )
                await conn.execute(
                    capabilities.insert().values(
                        provider_key=provider_key,
                        account_key=account_key,
                        upstream_model=f"model-{index}",
                    )
                )
            await conn.execute(
                accounts.delete().where(accounts.c.provider_key == removed[0], accounts.c.account_key == removed[1])
            )
            assert (await conn.execute(accounts.select().order_by(*accounts.primary_key.columns))).all() == (
                original_accounts[:2]
            )
            assert (await conn.execute(sync.select().order_by(*sync.primary_key.columns))).all() == [
                (*identity, f"attempt-{index}", attempted_at, "succeeded", attempted_at, None)
                for index, identity in enumerate(retained, start=1)
            ]
            assert (await conn.execute(capabilities.select().order_by(*capabilities.primary_key.columns))).all() == [
                (*identity, f"model-{index}") for index, identity in enumerate(retained, start=1)
            ]

        await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), OPTIONAL_REFRESH_REVISION))
        async with engine.connect() as conn:
            for table in tables:
                assert not await conn.run_sync(lambda db: sa_inspect(db).has_table(table.name))
            assert (await conn.execute(accounts.select().order_by(*accounts.primary_key.columns))).all() == (
                original_accounts[:2]
            )

        result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        assert result.current_revision == CURRENT_HEAD
        async with engine.connect() as conn:
            for table in tables:
                assert (await conn.execute(table.select())).all() == []
            assert (await conn.execute(accounts.select().order_by(*accounts.primary_key.columns))).all() == (
                original_accounts[:2]
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_provider_model_source_bindings_migration_round_trip_and_set_null(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'provider-model-source-bindings.sqlite'}"
    await to_thread.run_sync(lambda: run_upgrade(db_url, MODEL_CAPABILITIES_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    table_name = "provider_model_source_bindings"
    preserved_queries = (
        "SELECT * FROM model_sources ORDER BY id",
        "SELECT * FROM model_source_models ORDER BY id",
        "SELECT * FROM api_keys ORDER BY id",
        "SELECT * FROM api_key_model_sources ORDER BY api_key_id, source_id",
        f"SELECT {', '.join(sorted(PRE_ATTRIBUTION_COLUMNS))} FROM provider_accounts "
        "ORDER BY provider_key, account_key",
        "SELECT * FROM provider_account_model_sync ORDER BY provider_key, account_key",
        "SELECT * FROM provider_account_model_capabilities ORDER BY provider_key, account_key, upstream_model",
    )

    try:
        async with engine.begin() as conn:
            assert not await conn.run_sync(lambda db: sa_inspect(db).has_table(table_name))
            await conn.execute(
                text(
                    "INSERT INTO model_sources (id, name, kind, base_url) VALUES "
                    "('first', 'First', 'grok_subscription', 'https://example.invalid'), "
                    "('selected', 'Selected', 'grok_subscription', 'https://example.invalid')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO model_source_models (source_id, model, input_per_1m, is_enabled) VALUES "
                    "('first', 'grok/custom', 3.5, 1), ('selected', 'grok/custom', 7.5, 0)"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO api_keys (id, name, key_hash, key_prefix, is_active, source_assignment_scope_enabled) "
                    "VALUES ('key', 'Client', 'fixture-hash', 'fixture', 1, 1)"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO api_key_model_sources (api_key_id, source_id) VALUES "
                    "('key', 'first'), ('key', 'selected')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts "
                    "(provider_key, account_key, state, access_token_encrypted, last_refresh) "
                    "VALUES ('grok', 'existing', 'active', x'66697874757265', '2026-12-22 01:00:00')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO provider_account_model_sync "
                    "(provider_key, account_key, attempt_id, attempted_at, status, last_success_at) "
                    "VALUES ('grok', 'existing', 'attempt', '2026-12-22 01:00:00', 'succeeded', '2026-12-22 01:00:00')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO provider_account_model_capabilities (provider_key, account_key, upstream_model) "
                    "VALUES ('grok', 'existing', 'grok-model')"
                )
            )
            original_rows = [(await conn.execute(text(query))).all() for query in preserved_queries]

        result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        assert result.current_revision == CURRENT_HEAD
        async with engine.begin() as conn:
            columns = {
                column["name"]: column
                for column in await conn.run_sync(lambda db: sa_inspect(db).get_columns(table_name))
            }
            assert set(columns) == {"provider_key", "source_id"}
            assert columns["provider_key"]["type"].length == 64
            assert columns["provider_key"]["nullable"] is False
            assert columns["source_id"]["nullable"] is True
            pk = await conn.run_sync(lambda db: sa_inspect(db).get_pk_constraint(table_name))
            assert pk["constrained_columns"] == ["provider_key"]
            assert (await conn.execute(text(f"SELECT * FROM {table_name}"))).all() == []
            assert [(await conn.execute(text(query))).all() for query in preserved_queries] == original_rows
            await conn.execute(text(f"INSERT INTO {table_name} VALUES ('grok', 'selected')"))

        await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), MODEL_CAPABILITIES_REVISION))
        async with engine.connect() as conn:
            assert not await conn.run_sync(lambda db: sa_inspect(db).has_table(table_name))
            assert [(await conn.execute(text(query))).all() for query in preserved_queries] == original_rows

        result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        assert result.current_revision == CURRENT_HEAD
        async with engine.begin() as conn:
            assert (await conn.execute(text(f"SELECT * FROM {table_name}"))).all() == []
            assert [(await conn.execute(text(query))).all() for query in preserved_queries] == original_rows
            await conn.execute(text(f"INSERT INTO {table_name} VALUES ('grok', 'selected')"))
            await conn.execute(text("DELETE FROM model_sources WHERE id = 'selected'"))
            assert (await conn.execute(text(f"SELECT * FROM {table_name}"))).all() == [("grok", None)]
            assert (await conn.execute(text("SELECT id FROM model_sources"))).all() == [("first",)]
            assert (await conn.execute(text("PRAGMA foreign_key_check"))).all() == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_grok_billing_snapshots_migration_round_trip_and_scoped_cascade(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'grok-billing-snapshots.sqlite'}"
    await to_thread.run_sync(lambda: run_upgrade(db_url, ATTRIBUTION_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    snapshots = ProviderAccountBillingSnapshot.__table__
    assert isinstance(snapshots, Table)

    try:
        async with engine.begin() as conn:
            assert not await conn.run_sync(lambda db: sa_inspect(db).has_table(snapshots.name))
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts "
                    "(provider_key, account_key, state, access_token_encrypted, last_refresh) VALUES "
                    "('grok', 'removed', 'active', x'66697874757265', '2026-12-24 01:00:00'), "
                    "('gemini', 'retained', 'active', x'66697874757265', '2026-12-24 01:00:00')"
                )
            )

        result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        assert result.current_revision == CURRENT_HEAD
        async with engine.begin() as conn:
            columns = await conn.run_sync(lambda db: sa_inspect(db).get_columns(snapshots.name))
            assert {column["name"] for column in columns} == {
                "provider_key",
                "account_key",
                "snapshot_json",
                "observed_at",
                "grant_refreshed_at",
            }
            pk = await conn.run_sync(lambda db: sa_inspect(db).get_pk_constraint(snapshots.name))
            assert pk["constrained_columns"] == ["provider_key", "account_key"]
            await conn.execute(
                snapshots.insert(),
                [
                    {
                        "provider_key": provider,
                        "account_key": account,
                        "snapshot_json": '{"plan":"SuperGrok"}',
                        "observed_at": datetime(2026, 12, 24, 2),
                        "grant_refreshed_at": datetime(2026, 12, 24, 1),
                    }
                    for provider, account in (("grok", "removed"), ("gemini", "retained"))
                ],
            )
            await conn.execute(text("DELETE FROM provider_accounts WHERE provider_key = 'grok'"))
            assert (await conn.execute(snapshots.select())).all() == [
                ("gemini", "retained", '{"plan":"SuperGrok"}', datetime(2026, 12, 24, 2), datetime(2026, 12, 24, 1))
            ]
            assert (await conn.execute(text("PRAGMA foreign_key_check"))).all() == []

        await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), ATTRIBUTION_REVISION))
        async with engine.connect() as conn:
            assert not await conn.run_sync(lambda db: sa_inspect(db).has_table(snapshots.name))
            assert (await conn.execute(text("SELECT account_key FROM provider_accounts"))).all() == [("retained",)]

        result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        assert result.current_revision == CURRENT_HEAD
        async with engine.connect() as conn:
            assert (await conn.execute(snapshots.select())).all() == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_provider_account_owner_migration_round_trip_preserves_rows(tmp_path: Path):
    from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'provider-account-owner.sqlite'}"
    await to_thread.run_sync(lambda: run_upgrade(db_url, BILLING_SNAPSHOTS_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.begin() as conn:
            columns = {
                column["name"]
                for column in await conn.run_sync(lambda sync_conn: sa_inspect(sync_conn).get_columns(TABLE_NAME))
            }
            assert "owner_user_id" not in columns
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts ("
                    "provider_key, account_key, state, access_token_encrypted, last_refresh"
                    ") VALUES ('github_copilot', 'legacy-ownerless', 'active', x'6761414141', '2026-12-30 00:00:00')"
                )
            )
    finally:
        await engine.dispose()

    await to_thread.run_sync(lambda: run_upgrade(db_url, OWNER_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.connect() as conn:
            columns, indexes, foreign_keys = await conn.run_sync(
                lambda sync_conn: (
                    sa_inspect(sync_conn).get_columns(TABLE_NAME),
                    sa_inspect(sync_conn).get_indexes(TABLE_NAME),
                    sa_inspect(sync_conn).get_foreign_keys(TABLE_NAME),
                )
            )
            assert "owner_user_id" in {column["name"] for column in columns}
            assert "ix_provider_accounts_owner_user_id" in {index["name"] for index in indexes}
            assert any(
                key["referred_table"] == "dashboard_users" and key["constrained_columns"] == ["owner_user_id"]
                for key in foreign_keys
            )
            legacy_owner = (
                await conn.execute(
                    text("SELECT owner_user_id FROM provider_accounts WHERE account_key = 'legacy-ownerless'")
                )
            ).scalar_one()
            assert legacy_owner is None

        role_id = PRESET_ROLE_IDS[PresetRoleSlug.ADMIN]
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO dashboard_users (id, username, role_id) VALUES (:id, :username, :role_id)"),
                {"id": "owner-a", "username": "owner-a", "role_id": role_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts ("
                    "provider_key, account_key, state, access_token_encrypted, last_refresh, owner_user_id"
                    ") VALUES ('github_copilot', 'owned-account', 'active', x'6761414141', "
                    "'2026-12-30 00:00:00', 'owner-a')"
                )
            )
            await conn.execute(text("DELETE FROM dashboard_users WHERE id = 'owner-a'"))
            detached_owner = (
                await conn.execute(
                    text("SELECT owner_user_id FROM provider_accounts WHERE account_key = 'owned-account'")
                )
            ).scalar_one()
            retained_credentials = (
                await conn.execute(
                    text("SELECT access_token_encrypted FROM provider_accounts WHERE account_key = 'owned-account'")
                )
            ).scalar_one()
            assert detached_owner is None
            assert retained_credentials is not None
    finally:
        await engine.dispose()

    await to_thread.run_sync(lambda: run_upgrade(db_url, OWNER_REVISION, bootstrap_legacy=False))
    await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), BILLING_SNAPSHOTS_REVISION))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.connect() as conn:
            columns = {
                column["name"]
                for column in await conn.run_sync(lambda sync_conn: sa_inspect(sync_conn).get_columns(TABLE_NAME))
            }
            assert "owner_user_id" not in columns
            identities = (
                (await conn.execute(text("SELECT account_key FROM provider_accounts ORDER BY account_key")))
                .scalars()
                .all()
            )
            assert identities == ["legacy-ownerless", "owned-account"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_grok_rows_survive_copilot_migration_round_trip(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'grok-copilot-round-trip.sqlite'}"
    result = await to_thread.run_sync(lambda: run_upgrade(db_url, BILLING_SNAPSHOTS_REVISION, bootstrap_legacy=False))
    assert result.current_revision == BILLING_SNAPSHOTS_REVISION
    engine = _fk_enforcing_engine(db_url)
    identity = {"provider_key": "grok", "account_key": "fixture-grok"}
    log_ref = "00000000000040008000000000000001"
    refreshed_at = datetime(2026, 12, 24, 1)
    observed_at = datetime(2026, 12, 24, 2)
    models = [f"fixture-grok-model-{index}" for index in range(1, 5)]
    request_id = "fixture-grok-request"
    table_names = (
        TABLE_NAME,
        "provider_account_model_sync",
        "provider_account_model_capabilities",
        "provider_account_billing_snapshots",
        "request_logs",
    )

    try:
        async with engine.begin() as conn:
            metadata = MetaData()
            await conn.run_sync(lambda db: metadata.reflect(bind=db, only=table_names))
            accounts, sync, capabilities, snapshots, logs = (metadata.tables[name] for name in table_names)
            assert set(accounts.c.keys()) == PRE_ATTRIBUTION_COLUMNS | {"request_log_ref"}

            await conn.execute(
                accounts.insert().values(
                    **identity,
                    request_log_ref=log_ref,
                    email="fixture@example.invalid",
                    display_name="Fixture Grok",
                    identity_subject="fixture-subject",
                    state="active",
                    access_token_encrypted=b"fixture-access",
                    refresh_token_encrypted=b"fixture-refresh",
                    id_token_encrypted=b"fixture-id",
                    last_refresh=refreshed_at,
                    access_expires_at=datetime(2026, 12, 24, 3),
                    provider_project_id="fixture-project",
                    created_at=refreshed_at,
                    updated_at=observed_at,
                )
            )
            await conn.execute(
                sync.insert().values(
                    **identity,
                    attempt_id="fixture-attempt",
                    attempted_at=observed_at,
                    status="succeeded",
                    last_success_at=observed_at,
                    grant_refreshed_at=refreshed_at,
                )
            )
            await conn.execute(capabilities.insert(), [{**identity, "upstream_model": model} for model in models])
            await conn.execute(
                snapshots.insert().values(
                    **identity,
                    snapshot_json='{"plan":"fixture-plan"}',
                    observed_at=observed_at,
                    grant_refreshed_at=refreshed_at,
                )
            )
            await conn.execute(
                logs.insert().values(
                    request_id=request_id,
                    requested_at=observed_at,
                    model=models[0],
                    status="success",
                    input_tokens=31,
                    provider_account_ref=log_ref,
                    route_reason="rotation",
                    usage_origin="provider",
                )
            )
            queries = {
                table.name: table.select().order_by(*table.primary_key.columns)
                for table in (accounts, sync, capabilities, snapshots, logs)
            }
            original_rows = {name: (await conn.execute(query)).all() for name, query in queries.items()}
            assert [len(rows) for rows in original_rows.values()] == [1, 1, 4, 1, 1]

        async def assert_grok_rows(revision: str) -> None:
            async with engine.connect() as conn:
                assert (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one() == revision
                for name, query in queries.items():
                    assert (await conn.execute(query)).all() == original_rows[name], name
                attribution = await conn.execute(
                    text(
                        "SELECT a.provider_key, a.account_key, a.request_log_ref, l.request_id "
                        "FROM provider_accounts AS a JOIN request_logs AS l "
                        "ON a.request_log_ref = l.provider_account_ref"
                    )
                )
                assert attribution.all() == [(identity["provider_key"], identity["account_key"], log_ref, request_id)]
                assert (await conn.execute(text("PRAGMA foreign_key_check"))).all() == []

        await assert_grok_rows(BILLING_SNAPSHOTS_REVISION)

        result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        assert result.current_revision == CURRENT_HEAD
        await assert_grok_rows(CURRENT_HEAD)

        await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), BILLING_SNAPSHOTS_REVISION))
        await assert_grok_rows(BILLING_SNAPSHOTS_REVISION)

        result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
        assert result.current_revision == CURRENT_HEAD
        await assert_grok_rows(CURRENT_HEAD)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_copilot_oauth_config_migration_round_trip(tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'copilot-oauth-config.sqlite'}"
    await to_thread.run_sync(lambda: run_upgrade(db_url, OWNER_REVISION, bootstrap_legacy=False))
    engine = create_async_engine(db_url, future=True)
    try:
        async with engine.connect() as conn:
            columns = await conn.run_sync(lambda db: sa_inspect(db).get_columns("dashboard_settings"))
            assert "copilot_oauth_client_id" not in {column["name"] for column in columns}
        await to_thread.run_sync(lambda: run_upgrade(db_url, COPILOT_OAUTH_REVISION, bootstrap_legacy=False))
        async with engine.begin() as conn:
            columns = await conn.run_sync(lambda db: sa_inspect(db).get_columns("dashboard_settings"))
            names = {column["name"] for column in columns}
            assert "copilot_oauth_client_id" in names and "copilot_required_organization" in names
            await conn.execute(
                text(
                    "UPDATE dashboard_settings SET copilot_oauth_client_id = 'client-id', "
                    "copilot_required_organization = 'required-org' WHERE id = 1"
                )
            )
        await to_thread.run_sync(lambda: run_upgrade(db_url, COPILOT_OAUTH_REVISION, bootstrap_legacy=False))
        await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), OWNER_REVISION))
        async with engine.connect() as conn:
            columns = await conn.run_sync(lambda db: sa_inspect(db).get_columns("dashboard_settings"))
            names = {column["name"] for column in columns}
            assert "copilot_oauth_client_id" not in names and "copilot_required_organization" not in names
            assert (
                await conn.scalar(text("SELECT sticky_threads_enabled FROM dashboard_settings WHERE id = 1"))
                is not None
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_copilot_sessions_migration_round_trip(tmp_path: Path):
    from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'copilot-sessions.sqlite'}"
    await to_thread.run_sync(lambda: run_upgrade(db_url, COPILOT_OAUTH_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.connect() as conn:
            assert not await conn.run_sync(lambda db: sa_inspect(db).has_table("copilot_sessions"))
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO dashboard_users (id, username, role_id) VALUES (:id, :username, :role_id)"),
                {
                    "id": "owner-a",
                    "username": "owner-a",
                    "role_id": PRESET_ROLE_IDS[PresetRoleSlug.ADMIN],
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts ("
                    "provider_key, account_key, state, access_token_encrypted, last_refresh, owner_user_id"
                    ") VALUES ('github_copilot', 'account-a', 'active', x'6761414141', "
                    "'2026-12-30 00:00:00', 'owner-a')"
                )
            )
        await to_thread.run_sync(lambda: run_upgrade(db_url, COPILOT_SESSIONS_REVISION, bootstrap_legacy=False))
        async with engine.connect() as conn:
            assert await conn.run_sync(lambda db: sa_inspect(db).has_table("copilot_sessions"))
            indexes = await conn.run_sync(lambda db: sa_inspect(db).get_indexes("copilot_sessions"))
            assert "ix_copilot_sessions_owner_user_id" in {index["name"] for index in indexes}
            foreign_keys = await conn.run_sync(lambda db: sa_inspect(db).get_foreign_keys("copilot_sessions"))
            assert any(key["referred_table"] == "dashboard_users" for key in foreign_keys)
        with pytest.raises(IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO copilot_sessions (id, provider_key, account_key, model) "
                        "VALUES ('orphan-session', 'github_copilot', 'missing-account', 'gpt-test')"
                    )
                )
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO copilot_sessions (id, provider_key, account_key, owner_user_id, model) "
                    "VALUES ('session-1', 'github_copilot', 'account-a', 'owner-a', 'gpt-test')"
                )
            )
        await to_thread.run_sync(lambda: run_upgrade(db_url, COPILOT_SESSIONS_REVISION, bootstrap_legacy=False))
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT COUNT(*) FROM copilot_sessions")) == 1
        await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), COPILOT_OAUTH_REVISION))
        async with engine.connect() as conn:
            assert not await conn.run_sync(lambda db: sa_inspect(db).has_table("copilot_sessions"))
            retained = (
                await conn.execute(
                    text(
                        "SELECT owner_user_id, access_token_encrypted FROM provider_accounts "
                        "WHERE provider_key = 'github_copilot' AND account_key = 'account-a'"
                    )
                )
            ).one()
            assert retained[0] == "owner-a"
            assert retained[1] is not None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_copilot_usage_migration_preserves_existing_sessions(tmp_path: Path):
    from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'copilot-usage.sqlite'}"
    await to_thread.run_sync(lambda: run_upgrade(db_url, COPILOT_SESSIONS_REVISION, bootstrap_legacy=False))
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO dashboard_users (id, username, role_id) VALUES (:id, :username, :role_id)"),
                {
                    "id": "owner-a",
                    "username": "owner-a",
                    "role_id": PRESET_ROLE_IDS[PresetRoleSlug.ADMIN],
                },
            )
            await conn.execute(
                text(
                    "INSERT INTO provider_accounts ("
                    "provider_key, account_key, state, access_token_encrypted, last_refresh, owner_user_id"
                    ") VALUES ('github_copilot', 'account-a', 'active', x'6761414141', "
                    "'2026-12-30 00:00:00', 'owner-a')"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO copilot_sessions (id, provider_key, account_key, owner_user_id, model) "
                    "VALUES ('session-1', 'github_copilot', 'account-a', 'owner-a', 'gpt-test')"
                )
            )
        async with engine.connect() as conn:
            columns = {
                column["name"]
                for column in await conn.run_sync(lambda db: sa_inspect(db).get_columns("copilot_sessions"))
            }
            assert not COPILOT_USAGE_COLUMNS & columns

        await to_thread.run_sync(lambda: run_upgrade(db_url, COPILOT_USAGE_REVISION, bootstrap_legacy=False))
        async with engine.connect() as conn:
            columns = {
                column["name"]
                for column in await conn.run_sync(lambda db: sa_inspect(db).get_columns("copilot_sessions"))
            }
            assert COPILOT_USAGE_COLUMNS <= columns
            values = (
                await conn.execute(
                    text(
                        "SELECT input_tokens, output_tokens, premium_request_cost, usage_recorded_at "
                        "FROM copilot_sessions WHERE id = 'session-1'"
                    )
                )
            ).one()
            assert values == (None, None, None, None)
        async with engine.begin() as conn:
            await conn.execute(text("UPDATE copilot_sessions SET input_tokens = 100 WHERE id = 'session-1'"))
        await to_thread.run_sync(lambda: run_upgrade(db_url, COPILOT_USAGE_REVISION, bootstrap_legacy=False))
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT input_tokens FROM copilot_sessions WHERE id = 'session-1'")) == 100

        await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), COPILOT_SESSIONS_REVISION))
        async with engine.connect() as conn:
            columns = {
                column["name"]
                for column in await conn.run_sync(lambda db: sa_inspect(db).get_columns("copilot_sessions"))
            }
            assert not COPILOT_USAGE_COLUMNS & columns
            retained = (
                await conn.execute(
                    text(
                        "SELECT s.owner_user_id, a.access_token_encrypted FROM copilot_sessions s "
                        "JOIN provider_accounts a ON a.provider_key = s.provider_key "
                        "AND a.account_key = s.account_key WHERE s.id = 'session-1'"
                    )
                )
            ).one()
            assert retained[0] == "owner-a" and retained[1] is not None
    finally:
        await engine.dispose()
