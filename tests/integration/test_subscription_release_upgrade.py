"""Rehearse the subscription release upgrade and restore on synthetic SQLite data."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, closing
from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from anyio import to_thread
from sqlalchemy import inspect, select, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.clients.proxy import ProxyResponseError
from app.core.crypto import TokenEncryptor
from app.db.backup import create_sqlite_pre_migration_backup
from app.db.migrate import _build_alembic_config, run_upgrade
from app.db.models import Account, AccountStatus, ApiKeyUsageReservation, RequestLog, StickySessionKind
from app.modules.api_keys.last_used_coalescer import ApiKeyLastUsedCoalescer
from app.modules.api_keys.repository import ApiKeysRepository
from app.modules.api_keys.service import ApiKeyCreateData, ApiKeyRequestUsageBudget, ApiKeysService, LimitRuleInput
from app.modules.proxy.context_repository import ContextRepository
from app.modules.proxy.sticky_repository import StickySessionsRepository
from app.modules.request_logs.repository import RequestLogsRepository
from tests.integration.test_provider_accounts_migration import (
    ATTRIBUTION_REVISION,
    BILLING_SNAPSHOTS_REVISION,
    COPILOT_OAUTH_REVISION,
    COPILOT_SESSIONS_REVISION,
    COPILOT_USAGE_REVISION,
    CURRENT_HEAD,
    EXPECTED_COLUMNS,
    GEMINI_WEB_REVISION,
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
    GEMINI_WEB_REVISION,
)
RELEASE_TABLES = {
    "gemini_web_profiles",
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


_OWNER = "release-seat"
_DIALOG = "00000000-0000-4000-8000-000000000011"
_MODEL = "gpt-5.1"


@asynccontextmanager
async def _open_store(path: Path) -> AsyncGenerator[AsyncSession]:
    assert path.is_file()
    engine = _fk_enforcing_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            assert await session.scalar(text("PRAGMA foreign_keys")) == 1
            yield session
    finally:
        await engine.dispose()


def _keys(session: AsyncSession) -> ApiKeysService:
    return ApiKeysService(ApiKeysRepository(session), last_used_coalescer=ApiKeyLastUsedCoalescer())


async def _reserve(session: AsyncSession, key_id: str) -> str:
    reservation = await _keys(session).enforce_limits_for_request(
        key_id, request_model=_MODEL, request_usage_budget=ApiKeyRequestUsageBudget(input_tokens=100, output_tokens=20)
    )
    assert reservation is not None
    return reservation.reservation_id


async def _complete(session: AsyncSession, key_id: str, reservation_id: str, *, tokens: int) -> int:
    service = _keys(session)
    for _ in range(2):
        assert await service.finalize_usage_reservation(
            reservation_id,
            model=_MODEL,
            input_tokens=tokens,
            output_tokens=10,
            cached_input_tokens=5,
            cost_microdollars=2 * tokens,
        )
    # A timestamp and a client-supplied request ID need not be unique across the snapshot boundary.
    log = await RequestLogsRepository(session).add_log(
        account_id=_OWNER,
        api_key_id=key_id,
        conversation_id=_DIALOG,
        session_id=_DIALOG,
        request_id="repeated-id",
        requested_at=datetime(2026, 12, 30, 12),
        model=_MODEL,
        status="success",
        input_tokens=tokens,
        output_tokens=10,
        cached_input_tokens=5,
        cache_reported=True,
        cost_usd=2 * tokens / 1_000_000,
        latency_ms=10,
        error_code=None,
    )
    return log.id


async def _check_dialog(session: AsyncSession, credential: str, *, used: int, turns: int) -> None:
    assert (await session.execute(text("PRAGMA foreign_key_check"))).all() == []
    assert (await session.execute(text("PRAGMA integrity_check"))).scalars().all() == ["ok"]
    key = await _keys(session).validate_key(credential)
    assert key.account_assignment_scope_enabled and key.assigned_account_ids == [_OWNER]
    (limit,) = key.limits
    assert limit.current_value == used
    context = ContextRepository(session)
    owner = await context.get(_DIALOG, key.id)
    assert owner is not None and owner.owner_account_id == _OWNER
    assert await context.participants(_DIALOG) == [_OWNER]
    with pytest.raises(ProxyResponseError) as denied:
        await context.get(_DIALOG, "unrelated-client")
    assert denied.value.status_code == 403
    assert (
        await StickySessionsRepository(session).get_account_id(_DIALOG, kind=StickySessionKind.CODEX_SESSION) == _OWNER
    )
    details = await RequestLogsRepository(session).get_conversation_details(_DIALOG)
    assert details is not None and details.account_count == 1
    (stats,) = details.model_stats
    assert (stats.model, stats.request_count, stats.cached_input_tokens) == (_MODEL, turns, 5 * turns)


@pytest.mark.asyncio
async def test_release_restore_reconciles_dialog_and_charges_by_id(tmp_path: Path) -> None:
    database = tmp_path / "release.sqlite"
    restored = tmp_path / "recovered.sqlite"
    url = f"sqlite+aiosqlite:///{database}"
    result = await to_thread.run_sync(lambda: run_upgrade(url, BILLING_SNAPSHOTS_REVISION, bootstrap_legacy=False))
    assert result.current_revision == BILLING_SNAPSHOTS_REVISION
    cipher = TokenEncryptor(key_file=tmp_path / "fixture.key")
    async with _open_store(database) as session:
        session.add(
            Account(
                id=_OWNER,
                email="seat@example.invalid",
                plan_type="plus",
                status=AccountStatus.ACTIVE,
                last_refresh=datetime(2026, 12, 24),
                access_token_encrypted=cipher.encrypt("fixture-access"),
                refresh_token_encrypted=cipher.encrypt("fixture-refresh"),
                id_token_encrypted=cipher.encrypt("fixture-id"),
            )
        )
        await session.commit()
        client = await _keys(session).create_key(
            ApiKeyCreateData(
                name="Release check",
                allowed_models=[_MODEL],
                assigned_account_ids=[_OWNER],
                limits=[LimitRuleInput(limit_type="total_tokens", limit_window="5h", max_value=1000)],
            )
        )
        await ContextRepository(session).record(_DIALOG, client.id, _OWNER)
        await session.commit()
        await StickySessionsRepository(session).upsert(_DIALOG, _OWNER, kind=StickySessionKind.CODEX_SESSION)
        first = await _reserve(session, client.id)
        first_log = await _complete(session, client.id, first, tokens=50)
        pending = await _reserve(session, client.id)

    # Deliberately capture an in-flight reservation. A restore must expose this difference before traffic resumes.
    snapshot = await to_thread.run_sync(lambda: create_sqlite_pre_migration_backup(database, max_files=1))
    result = await to_thread.run_sync(lambda: run_upgrade(url, "head", bootstrap_legacy=False))
    assert result.current_revision == CURRENT_HEAD
    async with _open_store(database) as session:
        await _check_dialog(session, client.key, used=180, turns=1)
        late_log = await _complete(session, client.id, pending, tokens=30)
        new = await _reserve(session, client.id)
        new_log = await _complete(session, client.id, new, tokens=70)
        cancelled = await _reserve(session, client.id)
        assert await _keys(session).release_usage_reservation(cancelled)

    await to_thread.run_sync(_backup_sqlite, snapshot, restored)
    async with _open_store(database) as candidate, _open_store(restored) as recovered:
        assert await recovered.scalar(text("SELECT version_num FROM alembic_version")) == BILLING_SNAPSHOTS_REVISION
        await _check_dialog(candidate, client.key, used=180, turns=3)
        await _check_dialog(recovered, client.key, used=180, turns=1)
        for db in (candidate, recovered):
            account = await db.get(Account, _OWNER)
            assert account is not None and account.status == AccountStatus.ACTIVE
            assert cipher.decrypt(account.access_token_encrypted) == "fixture-access"

        log_rows = select(RequestLog.id, RequestLog.request_id, RequestLog.input_tokens, RequestLog.output_tokens)
        current_logs = {r.id: tuple(r[1:]) for r in await candidate.execute(log_rows)}
        restored_logs = {r.id: tuple(r[1:]) for r in await recovered.execute(log_rows)}
        assert restored_logs == {first_log: ("repeated-id", 50, 10)}
        assert current_logs == {**restored_logs, late_log: ("repeated-id", 30, 10), new_log: ("repeated-id", 70, 10)}
        assert current_logs.keys() - restored_logs.keys() == {late_log, new_log}

        async def ledger(db: AsyncSession) -> dict[str, tuple[str, int | None, int | None]]:
            rows = await db.scalars(select(ApiKeyUsageReservation))
            return {r.id: (r.status, r.items[0].actual_delta, r.cost_microdollars) for r in rows}

        current = await ledger(candidate)
        previous = await ledger(recovered)
        assert previous == {first: ("finalized", 60, 100), pending: ("reserved", None, None)}
        assert current == {
            first: previous[first],
            pending: ("finalized", 40, 60),
            new: ("finalized", 80, 140),
            cancelled: ("released", 0, None),
        }
        assert current.keys() - previous.keys() == {new, cancelled}
        assert {k for k in current.keys() & previous.keys() if current[k] != previous[k]} == {pending}
