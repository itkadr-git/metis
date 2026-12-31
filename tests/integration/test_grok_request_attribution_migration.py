from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
from alembic import command
from sqlalchemy import String, create_engine, inspect
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from app.db.migrate import _build_alembic_config, run_upgrade
from tests.integration.test_provider_accounts_migration import ATTRIBUTION_REVISION, CURRENT_HEAD

pytestmark = pytest.mark.integration

_PARENT = "20261222_030000_report_cache_coverage"
_INDEX = "uq_provider_accounts_request_log_ref"
_NEW_COLUMNS = {
    "provider_accounts": ("request_log_ref",),
    "request_logs": ("provider_account_ref", "route_reason", "usage_origin"),
}


def _insert_provider(conn: Connection, provider: str, account: str) -> None:
    conn.exec_driver_sql(
        """
        INSERT INTO provider_accounts
            (provider_key, account_key, access_token_encrypted, last_refresh, updated_at)
        VALUES (?, ?, x'66697874757265', '2026-12-22 00:00:00', '2026-12-22 01:00:00')
        """,
        (provider, account),
    )


def _insert_log(conn: Connection, request_id: str, account_id: str | None) -> None:
    conn.exec_driver_sql(
        """
        INSERT INTO request_logs (request_id, account_id, model, status, input_tokens, cache_reported)
        VALUES (?, ?, 'fixture-model', 'success', 31, 1)
        """,
        (request_id, account_id),
    )


def _legacy_rows(conn: Connection) -> dict[str, list[dict[str, object]]]:
    return {
        table: [
            {name: value for name, value in row.items() if name not in _NEW_COLUMNS.get(table, ())}
            for row in conn.exec_driver_sql(f"SELECT * FROM {table} ORDER BY {key}").mappings()
        ]
        for table, key in (
            ("accounts", "id"),
            ("provider_accounts", "provider_key, account_key"),
            ("provider_account_model_capabilities", "provider_key, account_key, upstream_model"),
            ("request_logs", "id"),
        )
    }


def _storage(conn: Connection) -> list[tuple[str, int]]:
    return [
        (name, rootpage)
        for name, rootpage in conn.exec_driver_sql(
            """
            SELECT name, rootpage FROM sqlite_schema
            WHERE tbl_name IN ('provider_accounts', 'request_logs') AND name != ?
            ORDER BY name
        """,
            (_INDEX,),
        )
    ]


def _assert_schema(conn: Connection, *, expanded: bool) -> None:
    schema = inspect(conn)
    for table, names in _NEW_COLUMNS.items():
        columns = {column["name"]: column for column in schema.get_columns(table)}
        if not expanded:
            assert set(names).isdisjoint(columns)
            continue
        for name in names:
            column = columns[name]
            assert isinstance(column["type"], String) and column["type"].length == 32
            assert column["nullable"] and column["default"] is None
    indexes = {index["name"]: index for index in schema.get_indexes("provider_accounts")}
    if expanded:
        assert indexes[_INDEX]["unique"] and indexes[_INDEX]["column_names"] == ["request_log_ref"]
    else:
        assert _INDEX not in indexes


def _references(conn: Connection, grok_accounts: set[str]) -> dict[str, str]:
    refs: dict[str, str] = {}
    for provider, account, ref in conn.exec_driver_sql(
        "SELECT provider_key, account_key, request_log_ref FROM provider_accounts"
    ):
        if provider == "grok" and account in grok_accounts:
            parsed = UUID(hex=ref)
            assert parsed.version == 4 and parsed.hex == ref
            refs[account] = ref
        else:
            assert ref is None
    assert refs.keys() == grok_accounts and len(set(refs.values())) == len(refs)
    return refs


def _assert_unattributed_logs(conn: Connection, count: int) -> None:
    assert (
        conn.exec_driver_sql(
            "SELECT provider_account_ref, route_reason, usage_origin FROM request_logs ORDER BY id"
        ).all()
        == [(None, None, None)] * count
    )


def test_grok_request_attribution_migration_round_trip(tmp_path: Path) -> None:
    db_path = tmp_path / "grok-request-attribution.sqlite"
    url = f"sqlite+aiosqlite:///{db_path}"
    config = _build_alembic_config(url)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert run_upgrade(url, _PARENT, bootstrap_legacy=False).current_revision == _PARENT
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            for provider, account in (("grok", "shared"), ("grok", "second"), ("gemini", "shared")):
                _insert_provider(conn, provider, account)
            conn.exec_driver_sql("""
                INSERT INTO provider_account_model_capabilities (provider_key, account_key, upstream_model)
                VALUES ('grok', 'shared', 'fixture-model')
            """)
            conn.exec_driver_sql("""
                INSERT INTO accounts (id, email, plan_type, access_token_encrypted, refresh_token_encrypted,
                                      id_token_encrypted, last_refresh, status, codex_installation_id)
                VALUES ('codex', 'fixture@example.invalid', 'free', x'01', x'02', x'03', '2026-12-22 00:00:00',
                        'active', '00000000-0000-4000-8000-000000000001')
            """)
            _insert_log(conn, "historical-codex", "codex")
            _insert_log(conn, "historical-grok", None)
            before = _legacy_rows(conn)
            storage = _storage(conn)
            foreign_keys = {table: inspect(conn).get_foreign_keys(table) for table in _NEW_COLUMNS}
            _assert_schema(conn, expanded=False)

        assert run_upgrade(url, ATTRIBUTION_REVISION, bootstrap_legacy=False).current_revision == ATTRIBUTION_REVISION
        with engine.begin() as conn:
            _assert_schema(conn, expanded=True)
            assert _legacy_rows(conn) == before
            assert _storage(conn) == storage
            assert {table: inspect(conn).get_foreign_keys(table) for table in _NEW_COLUMNS} == foreign_keys
            refs = _references(conn, {"shared", "second"})
            _assert_unattributed_logs(conn, 2)

            _insert_provider(conn, "grok", "old-writer")
            _insert_log(conn, "old-writer", None)
            assert _references(conn, {"shared", "second"}) == refs
            _assert_unattributed_logs(conn, 3)
            with pytest.raises(IntegrityError), conn.begin_nested():
                conn.exec_driver_sql(
                    "UPDATE provider_accounts SET request_log_ref = ? WHERE account_key = 'old-writer'",
                    (refs["shared"],),
                )
            conn.exec_driver_sql(
                """
                UPDATE request_logs SET provider_account_ref = ?, route_reason = 'rotation', usage_origin = 'provider'
                WHERE request_id = 'old-writer'
                """,
                (refs["shared"],),
            )
            before = _legacy_rows(conn)

        command.downgrade(config, _PARENT)
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == _PARENT
            _assert_schema(conn, expanded=False)
            assert _legacy_rows(conn) == before
            assert _storage(conn) == storage
            assert {table: inspect(conn).get_foreign_keys(table) for table in _NEW_COLUMNS} == foreign_keys
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []

        assert run_upgrade(url, ATTRIBUTION_REVISION, bootstrap_legacy=False).current_revision == ATTRIBUTION_REVISION
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            _assert_schema(conn, expanded=True)
            assert _legacy_rows(conn) == before
            assert _storage(conn) == storage
            _assert_unattributed_logs(conn, 3)
            new_refs = _references(conn, {"shared", "second", "old-writer"})
            assert set(new_refs.values()).isdisjoint(refs.values())
            conn.exec_driver_sql(
                "UPDATE request_logs SET provider_account_ref = ?, route_reason = 'rotation', "
                "usage_origin = 'provider' WHERE request_id = 'old-writer'",
                (new_refs["shared"],),
            )
            conn.exec_driver_sql("DELETE FROM provider_accounts WHERE provider_key = 'grok' AND account_key = 'shared'")
            assert conn.exec_driver_sql("SELECT * FROM provider_account_model_capabilities").all() == []
            assert (
                conn.exec_driver_sql(
                    "SELECT provider_account_ref FROM request_logs WHERE request_id = 'old-writer'"
                ).scalar_one()
                == new_refs["shared"]
            )
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []

        assert run_upgrade(url, "head", bootstrap_legacy=False).current_revision == CURRENT_HEAD
        with engine.connect() as conn:
            _assert_schema(conn, expanded=True)
            assert _references(conn, {"second", "old-writer"}) == {
                key: new_refs[key] for key in ("second", "old-writer")
            }
            assert conn.exec_driver_sql(
                "SELECT provider_account_ref, route_reason, usage_origin FROM request_logs "
                "WHERE request_id = 'old-writer'"
            ).one() == (new_refs["shared"], "rotation", "provider")
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").all() == []
    finally:
        engine.dispose()
