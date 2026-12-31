"""Rehearse the subscription release upgrade and restore on synthetic SQLite data."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from anyio import to_thread
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.migrate import _build_alembic_config, run_upgrade
from tests.integration.test_provider_accounts_migration import (
    ATTRIBUTION_REVISION,
    BILLING_SNAPSHOTS_REVISION,
    COPILOT_OAUTH_REVISION,
    COPILOT_SESSIONS_REVISION,
    COPILOT_USAGE_REVISION,
    CURRENT_HEAD,
    EXPECTED_COLUMNS,
    MODEL_CAPABILITIES_REVISION,
    OPTIONAL_REFRESH_REVISION,
    OWNER_REVISION,
    PRE_ATTRIBUTION_COLUMNS,
    _fk_enforcing_engine,
    _script_heads,
    _table_state,
)

pytestmark = pytest.mark.integration

RELEASE_REVISIONS = (
    MODEL_CAPABILITIES_REVISION,
    "20261222_020000_provider_model_source_bindings",
    "20261222_030000_report_cache_coverage",
    ATTRIBUTION_REVISION,
    BILLING_SNAPSHOTS_REVISION,
    OWNER_REVISION,
    COPILOT_OAUTH_REVISION,
    COPILOT_SESSIONS_REVISION,
    COPILOT_USAGE_REVISION,
)
RELEASE_TABLES = {
    "provider_account_billing_snapshots",
    "copilot_sessions",
    "provider_account_model_sync",
    "provider_account_model_capabilities",
    "provider_model_source_bindings",
}
RELEASE_LOG_COLUMNS = {"cache_reported", "provider_account_ref", "route_reason", "usage_origin"}
RELEASE_ROLLUP_COLUMNS = {"cache_usage_known_requests", "cache_sample_input_tokens", "cache_sample_cached_tokens"}
PRESERVED_QUERIES = {
    "provider_accounts": (
        f"SELECT {', '.join(sorted(PRE_ATTRIBUTION_COLUMNS))} FROM provider_accounts ORDER BY provider_key, account_key"
    ),
    "provider_activations": "SELECT * FROM provider_activations ORDER BY provider_key, account_key, program",
    "model_sources": "SELECT * FROM model_sources ORDER BY id",
    "model_source_models": "SELECT * FROM model_source_models ORDER BY id",
    "api_keys": "SELECT * FROM api_keys ORDER BY id",
    "api_key_model_sources": "SELECT * FROM api_key_model_sources ORDER BY api_key_id, source_id",
}


async def _seed_legacy_data(conn: AsyncConnection) -> None:
    # Shared account keys across providers exercise the composite identity.
    await conn.execute(
        text(
            "INSERT INTO provider_accounts (provider_key, account_key, email, display_name, identity_subject, state, "
            "access_token_encrypted, refresh_token_encrypted, id_token_encrypted, last_refresh, "
            "access_expires_at, provider_project_id) VALUES "
            "(:provider, :account, :email, :display, :subject, 'active', :access, :refresh, :id_token, "
            "'2026-12-20 00:00:00', '2026-12-23 00:00:00', :project)"
        ),
        [
            {
                "provider": provider,
                "account": account,
                "email": f"fixture-{index}@example.invalid",
                "display": f"Fixture {index}",
                "subject": f"subject-{index}",
                "access": b"\x00\xffaccess" + bytes([index]),
                "refresh": None if index % 2 == 0 else b"\x00\xferefresh" + bytes([index]),
                "id_token": None if index % 2 else b"\x00\xfdidentity" + bytes([index]),
                "project": f"project-{index}",
            }
            for index, (provider, account) in enumerate(
                [
                    ("grok", "shared"),
                    ("grok", "other"),
                    ("cursor", "shared"),
                    ("gemini", "shared"),
                    ("antigravity", "shared"),
                    ("github_copilot", "shared"),
                ]
            )
        ],
    )
    await conn.execute(
        text(
            "INSERT INTO provider_activations (provider_key, account_key, program, state) "
            "VALUES ('antigravity', 'shared', 'antigravity_promo', 'activated')"
        )
    )
    await conn.execute(
        text(
            "INSERT INTO model_sources (id, name, kind, base_url, api_key_encrypted) VALUES "
            "('compatible', 'Compatible', 'openai_compatible', 'https://example.invalid', :cipher), "
            "('subscription', 'Subscription', 'grok_subscription', 'https://example.invalid', NULL)"
        ),
        {"cipher": b"\x00\xffsource"},
    )
    await conn.execute(
        text(
            "INSERT INTO model_source_models (source_id, model, input_per_1m, is_enabled) VALUES "
            "('compatible', 'fixture-model', 3.5, 1), ('subscription', 'fixture-model', 7.5, 0)"
        )
    )
    await conn.execute(
        text(
            "INSERT INTO api_keys (id, name, key_hash, key_prefix, is_active, source_assignment_scope_enabled) VALUES "
            "('scoped', 'Scoped', 'fixture-hash-a', 'fixture-a', 1, 1), "
            "('other', 'Other', 'fixture-hash-b', 'fixture-b', 1, 1)"
        )
    )
    await conn.execute(
        text(
            "INSERT INTO api_key_model_sources (api_key_id, source_id) VALUES "
            "('scoped', 'compatible'), ('scoped', 'subscription'), ('other', 'compatible')"
        )
    )


async def _legacy_rows(conn: AsyncConnection) -> dict[str, list[tuple[object, ...]]]:
    return {
        table: [tuple(row) for row in (await conn.execute(text(query)))] for table, query in PRESERVED_QUERIES.items()
    }


def _backup_sqlite(source: Path, destination: Path) -> None:
    with (
        closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as src,
        closing(sqlite3.connect(destination)) as dst,
    ):
        src.backup(dst)


async def _assert_release_state(db_url: str, original: dict[str, list[tuple[object, ...]]], *, upgraded: bool) -> None:
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.connect() as conn:
            revision = CURRENT_HEAD if upgraded else OPTIONAL_REFRESH_REVISION
            assert (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars().all() == [revision]
            assert await conn.run_sync(_table_state) == {
                "columns": EXPECTED_COLUMNS if upgraded else PRE_ATTRIBUTION_COLUMNS,
                "pk": ["provider_key", "account_key"],
            }
            columns = await conn.run_sync(lambda db: inspect(db).get_columns("provider_accounts"))
            assert next(column for column in columns if column["name"] == "refresh_token_encrypted")["nullable"]
            actual = await _legacy_rows(conn)
            for table, rows in original.items():
                if actual[table] != rows:
                    pytest.fail(f"Legacy rows changed in {table} at {revision}", pytrace=False)
            assert (await conn.execute(text("PRAGMA foreign_key_check"))).all() == []
            assert (await conn.execute(text("PRAGMA integrity_check"))).scalars().all() == ["ok"]

            tables = set(await conn.run_sync(lambda db: inspect(db).get_table_names()))
            log_columns = set(
                await conn.run_sync(lambda db: [c["name"] for c in inspect(db).get_columns("request_logs")])
            )
            rollup_columns = set(
                await conn.run_sync(
                    lambda db: [c["name"] for c in inspect(db).get_columns("request_report_hourly_rollups")]
                )
            )
            if upgraded:
                assert RELEASE_TABLES <= tables
                assert RELEASE_LOG_COLUMNS <= log_columns
                assert RELEASE_ROLLUP_COLUMNS <= rollup_columns
                for table in sorted(RELEASE_TABLES):
                    assert (await conn.execute(text(f"SELECT COUNT(*) FROM {table}"))).scalar_one() == 0
                refs = (await conn.execute(text("SELECT provider_key, request_log_ref FROM provider_accounts"))).all()
                grok_refs = [ref for provider, ref in refs if provider == "grok"]
                assert len(grok_refs) == 2
                assert all(isinstance(ref, str) and len(ref) == 32 for ref in grok_refs)
                assert len(set(grok_refs)) == 2
                assert all(ref is None for provider, ref in refs if provider != "grok")
            else:
                assert not RELEASE_TABLES & tables
                assert not RELEASE_LOG_COLUMNS & log_columns
                assert not RELEASE_ROLLUP_COLUMNS & rollup_columns
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_subscription_release_upgrade_round_trip_and_snapshot_restore(tmp_path: Path) -> None:
    database = tmp_path / "candidate.sqlite"
    backup = tmp_path / "pre-upgrade.sqlite"
    restored = tmp_path / "restored.sqlite"
    db_url = f"sqlite+aiosqlite:///{database}"
    assert _script_heads() == {CURRENT_HEAD}
    script = ScriptDirectory.from_config(_build_alembic_config(db_url))
    assert (
        tuple(rev.revision for rev in script.iterate_revisions(CURRENT_HEAD, OPTIONAL_REFRESH_REVISION))
        == (RELEASE_REVISIONS[::-1])
    )
    result = await to_thread.run_sync(lambda: run_upgrade(db_url, OPTIONAL_REFRESH_REVISION, bootstrap_legacy=False))
    assert result.current_revision == OPTIONAL_REFRESH_REVISION
    engine = _fk_enforcing_engine(db_url)
    try:
        async with engine.begin() as conn:
            await _seed_legacy_data(conn)
            original = await _legacy_rows(conn)
    finally:
        await engine.dispose()
    assert len(original["provider_accounts"]) == 6
    assert len(original["api_key_model_sources"]) == 3
    await _assert_release_state(db_url, original, upgraded=False)
    await to_thread.run_sync(_backup_sqlite, database, backup)

    result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
    assert result.current_revision == CURRENT_HEAD
    await _assert_release_state(db_url, original, upgraded=True)

    # Restore the pre-upgrade snapshot to a different file while the candidate is still at head.
    await to_thread.run_sync(_backup_sqlite, backup, restored)
    await _assert_release_state(f"sqlite+aiosqlite:///{restored}", original, upgraded=False)

    await to_thread.run_sync(lambda: command.downgrade(_build_alembic_config(db_url), OPTIONAL_REFRESH_REVISION))
    await _assert_release_state(db_url, original, upgraded=False)
    result = await to_thread.run_sync(lambda: run_upgrade(db_url, "head", bootstrap_legacy=False))
    assert result.current_revision == CURRENT_HEAD
    await _assert_release_state(db_url, original, upgraded=True)
    await _assert_release_state(f"sqlite+aiosqlite:///{restored}", original, upgraded=False)
