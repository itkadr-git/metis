from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import BigInteger, Boolean, create_engine, inspect, text
from sqlalchemy.engine import Connection

from app.db.migrate import _build_alembic_config, run_upgrade

pytestmark = pytest.mark.integration

_PARENT = "20261222_020000_provider_model_source_bindings"
_REVISION = "20261222_030000_report_cache_coverage"
_LOGS = "request_logs"
_ROLLUPS = "request_report_hourly_rollups"
_STATE = "account_usage_rollup_state"
_NEW_COLUMNS = {
    _LOGS: ("cache_reported",),
    _ROLLUPS: ("cache_usage_known_requests", "cache_sample_input_tokens", "cache_sample_cached_tokens"),
}


def _insert_with_legacy_columns(conn: Connection, request_id: str, bucket: int) -> None:
    conn.execute(
        text("""
            INSERT INTO request_logs
                (request_id, model, status, requested_at, input_tokens, cached_input_tokens, output_tokens,
                 cost_usd, api_key_id, conversation_id, useragent_group)
            VALUES (:request_id, 'm1', 'success', '2026-03-01 03:00:00', 9000, 4000, 80,
                    0.125, 'key', 'thread', 'CLI')
        """),
        {"request_id": request_id},
    )
    conn.execute(
        text("""
            INSERT INTO request_report_hourly_rollups
                (bucket_epoch, account_id, api_key_id, model, useragent_group, conversation_id, first_requested_at,
                 request_count, error_count, cancelled_count, input_tokens, output_tokens, reasoning_tokens,
                 reasoning_usage_known_requests, cached_input_tokens, cost_usd)
            VALUES (:bucket, 'acct', 'key', 'm1', 'CLI', 'thread', '2026-03-01 00:01:00',
                    12, 2, 1, 9000000000, 1160, 300, 6, 4000000000, 2.5)
        """),
        {"bucket": bucket},
    )


def _legacy_rows(conn: Connection) -> dict[str, list[dict[str, object]]]:
    return {
        table: [
            {name: value for name, value in row.items() if name not in _NEW_COLUMNS.get(table, ())}
            for row in conn.exec_driver_sql(f"SELECT * FROM {table} ORDER BY {key}").mappings()
        ]
        for table, key in ((_LOGS, "id"), (_ROLLUPS, "bucket_epoch"), (_STATE, "id"))
    }


def _indexes(conn: Connection) -> set[tuple[str, str]]:
    # SQLite's schema also lists expression and implicit indexes omitted by reflection.
    return {
        (table, name)
        for table, name in conn.exec_driver_sql("""
            SELECT tbl_name, name FROM sqlite_schema
            WHERE type = 'index' AND tbl_name IN ('request_logs', 'request_report_hourly_rollups',
                                                  'account_usage_rollup_state')
        """)
    }


def _assert_coverage_columns(conn: Connection, *, expanded: bool) -> None:
    schema = inspect(conn)
    for table, names in _NEW_COLUMNS.items():
        columns = {column["name"]: column for column in schema.get_columns(table)}
        if not expanded:
            assert set(names).isdisjoint(columns)
            continue
        for name in names:
            column = columns[name]
            if table == _LOGS:
                assert isinstance(column["type"], Boolean)
                assert column["nullable"] and column["default"] is None
            else:
                assert isinstance(column["type"], BigInteger)
                assert not column["nullable"] and column["default"] is not None
        expected = (None,) if table == _LOGS else (0, 0, 0)
        rows = conn.exec_driver_sql(f"SELECT {', '.join(names)} FROM {table}").all()
        assert rows and all(row == expected for row in rows)


def test_report_cache_coverage_migration_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "report-cache-coverage.sqlite"
    url = f"sqlite+aiosqlite:///{db_path}"
    config = _build_alembic_config(url)
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        assert run_upgrade(url, _PARENT, bootstrap_legacy=False).current_revision == _PARENT
        with engine.begin() as conn:
            # Keep a folded bucket whose raw rows have already been pruned.
            _insert_with_legacy_columns(conn, "historical-tail", 1772323200)
            state = conn.exec_driver_sql("""
                UPDATE account_usage_rollup_state
                SET folded_through = '2026-03-01 01:00:00', hourly_folded_through = '2026-03-01 02:00:00',
                    conversation_folded_through = '2026-03-01 02:00:00',
                    reports_folded_through = '2026-03-01 03:00:00'
                WHERE id = 1
            """)
            assert state.rowcount == 1
            before = _legacy_rows(conn)
            indexes = _indexes(conn)
            assert any(table == _LOGS for table, _ in indexes)
            _assert_coverage_columns(conn, expanded=False)

        assert run_upgrade(url, _REVISION, bootstrap_legacy=False).current_revision == _REVISION
        revision = ScriptDirectory.from_config(config).get_revision(_REVISION)
        assert revision is not None and revision.down_revision == _PARENT
        with engine.begin() as conn:
            assert _legacy_rows(conn) == before
            assert indexes <= _indexes(conn)
            _assert_coverage_columns(conn, expanded=True)

            _insert_with_legacy_columns(conn, "old-writer", 1772326800)
            _assert_coverage_columns(conn, expanded=True)
            before = _legacy_rows(conn)
            conn.exec_driver_sql("UPDATE request_logs SET cache_reported = 1 WHERE request_id = 'old-writer'")
            conn.exec_driver_sql("""
                UPDATE request_report_hourly_rollups
                SET cache_usage_known_requests = 1, cache_sample_input_tokens = 9000, cache_sample_cached_tokens = 4000
                WHERE bucket_epoch = 1772326800
            """)

        command.downgrade(config, _PARENT)
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == _PARENT
            assert _legacy_rows(conn) == before
            assert indexes <= _indexes(conn)
            _assert_coverage_columns(conn, expanded=False)

        assert run_upgrade(url, _REVISION, bootstrap_legacy=False).current_revision == _REVISION
        with engine.connect() as conn:
            assert _legacy_rows(conn) == before
            assert indexes <= _indexes(conn)
            _assert_coverage_columns(conn, expanded=True)
    finally:
        engine.dispose()
