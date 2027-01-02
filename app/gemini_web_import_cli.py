"""One-time import of reviewed web profile metadata into an existing Metis store."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config.settings import get_settings
from app.db.migrate import _build_alembic_config
from app.db.migration_url import to_sync_database_url
from app.db.sqlite_utils import sqlite_engine_db_path
from app.gemini_review_cli import read_google_profiles
from app.modules.account_providers.gemini_web_profiles import WebImportError, WebProfileBatch, transfer_web_profiles


def _engine(database_url: str, *, apply: bool) -> Engine:
    url = make_url(to_sync_database_url(database_url))
    if url.get_backend_name() == "postgresql":
        return create_engine(url, hide_parameters=True, isolation_level="READ COMMITTED")
    if url.get_backend_name() != "sqlite" or url.query:
        raise WebImportError("Выберите существующую базу PostgreSQL или файл SQLite без параметров URI.")
    path = sqlite_engine_db_path(database_url)
    if path is None or not path.is_file():
        raise WebImportError("Файл базы Metis не найден.")
    uri = path.resolve(strict=True).as_uri() + ("?mode=rw" if apply else "?mode=ro")
    return create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True, timeout=30), hide_parameters=True)


def run_import(registry: Path, company_id: str, *, apply: str | None, as_json: bool) -> None:
    try:
        batch = WebProfileBatch.from_registry(company_id, *read_google_profiles(registry))
    except WebImportError as exc:
        raise SystemExit(str(exc)) from None
    except (OSError, ValueError):
        raise SystemExit("Проверьте UUID организации и формат опубликованного реестра Google AI.") from None
    writing = apply is not None
    if writing and apply != batch.digest:
        raise SystemExit("Отпечаток отличается. Повторите предпросмотр переноса.")
    try:
        url = get_settings().database_url
        expected = ScriptDirectory.from_config(_build_alembic_config(url)).get_heads()
        engine = _engine(url, apply=writing)
        try:
            with Session(engine) as session, session.begin():
                if not writing and engine.dialect.name == "postgresql":
                    session.execute(text("SET TRANSACTION READ ONLY"))
                heads = MigrationContext.configure(session.connection()).get_current_heads()
                if len(expected) != 1 or heads != tuple(expected):
                    raise WebImportError("Сначала обновите схему базы Metis до текущей версии.")
                result = transfer_web_profiles(session, batch, apply=writing)
        finally:
            engine.dispose()
    except WebImportError as exc:
        raise SystemExit(str(exc)) from None
    except (SQLAlchemyError, OSError, ValueError):
        raise SystemExit("Ошибка базы Metis. Проверьте её состояние и повторите предпросмотр.") from None
    if as_json:
        print(
            json.dumps(
                {
                    "status": "applied" if writing else "preview",
                    "digest": batch.digest,
                    "newProfiles": result.added,
                    "existing": result.existing,
                    "totalAfter": result.total,
                }
            )
        )
        return
    action = "Добавлено" if writing else "К добавлению"
    print(f"{action}: {len(result.added)}. Уже есть: {result.existing}. Всего после переноса: {result.total}.")
    if result.added:
        print("Номера профилей:", ", ".join(map(str, result.added)))
    if not writing:
        print(f"Для записи добавьте --apply {batch.digest}")
    print("Переносятся только номера и адреса. Состояние входа проверяется отдельно.")
