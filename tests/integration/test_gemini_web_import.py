from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import cli
from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug
from app.core.auth.dashboard_users_cache import get_dashboard_users_cache
from app.core.config.settings import get_settings
from app.db.migrate import _build_alembic_config, check_schema_drift, run_upgrade, stamp_revision
from app.db.models import AuditLog, DashboardUser, GeminiWebProfile, ModelSource, ProviderAccount
from app.db.session import SessionLocal
from app.main import create_app
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE, get_dashboard_session_store
from tests.integration.test_gemini_review_cli import _BRIDGE, _profile
from tests.integration.test_provider_accounts_migration import COPILOT_USAGE_REVISION, GEMINI_WEB_REVISION

pytestmark = pytest.mark.integration
_URL = "/api/provider-accounts/gemini-web-profiles"
_COMPANY = str(uuid4())
_OTHER = str(uuid4())


def _document(count: int, company: str = _COMPANY) -> bytes:
    rows = [_profile(n, f" Member.{n}+web@Example.ORG ") for n in range(count, 0, -1)]
    return json.dumps({"company_id": company, "accounts": rows}).encode()


def _args(path: Path, company: str = _COMPANY) -> list[str]:
    return ["gemini-web-import", "--registry", str(path), "--company-id", company, "--json"]


def _invoke(capsys, *args):
    cli.main(list(args))
    output = capsys.readouterr()
    assert all(value not in output.out + output.err for value in ("@", _BRIDGE, _COMPANY, _OTHER))
    return json.loads(output.out)


@pytest.fixture
async def ready(db_setup):
    await asyncio.to_thread(stamp_revision, get_settings().database_url, "head")
    async with SessionLocal() as db, db.begin():
        for role in (PresetRoleSlug.ADMIN, PresetRoleSlug.OPERATOR):
            db.add(DashboardUser(id=role.value, username=role.value, role_id=PRESET_ROLE_IDS[role]))
    await get_dashboard_users_cache().invalidate()
    try:
        yield
    finally:
        await get_dashboard_users_cache().invalidate()


def _session(role):
    return get_dashboard_session_store().create_user_session(
        role, 0, password_verified=True, totp_verified=True, ttl_seconds=900
    )


async def _snapshot():
    async with SessionLocal() as db:
        profiles = list(await db.execute(select(GeminiWebProfile.__table__).order_by(GeminiWebProfile.number)))
        audits = list(
            await db.scalars(select(AuditLog.details).where(AuditLog.action == "gemini_web_profiles_imported"))
        )
        return profiles, audits


@pytest.mark.asyncio
async def test_web_transfer_survives_source_removal_and_separates_api_accounts(ready, tmp_path, capsys, monkeypatch):
    source = tmp_path / "published.json"
    source.write_bytes(_document(52))
    args = _args(source)
    preview = _invoke(capsys, *args)
    assert preview["status"] == "preview" and preview["newProfiles"] == list(range(1, 53))
    assert preview["existing"] == 0 and preview["totalAfter"] == 52
    assert await _snapshot() == ([], [])
    digest = preview["digest"]
    assert _invoke(capsys, *args, "--apply", digest) == preview | {"status": "applied"}
    saved, audits = await _snapshot()
    assert len(saved) == 52 and len(audits) == 1
    assert json.loads(audits[0]) == {"added": 52, "existing": 0, "total": 52}
    assert source.read_bytes() == _document(52)
    source.unlink()
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="https://testserver") as client:
        assert (await client.get(_URL)).status_code in (401, 403)
        client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("operator"))
        assert (await client.get(_URL)).status_code == 403
        client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("admin"))
        response = await client.get(_URL)
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        assert set(response.json()) == {"profiles"} and _COMPANY not in response.text and _BRIDGE not in response.text
        rows = response.json()["profiles"]
        assert [row["number"] for row in rows] == list(range(1, 53))
        for n, row in enumerate(rows, 1):
            assert set(row) == {"number", "email", "status", "importedAt"}
            assert row["email"] == f"member.{n}+web@example.org"
            assert row["status"] == "unverified" and row["importedAt"].endswith("Z")
        assert (await client.get("/api/provider-accounts?provider=gemini")).json() == {"accounts": []}
    async with SessionLocal() as db:
        assert await db.scalar(select(ProviderAccount)) is None
        assert await db.scalar(select(ModelSource)) is None
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(_document(52))))
    repeat = _invoke(capsys, *_args(Path("-")), "--apply", digest)
    assert repeat == preview | {"status": "applied", "newProfiles": [], "existing": 52}
    assert await _snapshot() == (saved, audits)


@pytest.mark.asyncio
async def test_snapshot_change_conflicts_and_reduced_batch(ready, tmp_path, capsys):
    path = tmp_path / "registry.json"
    args = _args(path)
    path.write_bytes(_document(2))
    digest = _invoke(capsys, *args)["digest"]
    path.write_bytes(_document(3))
    with pytest.raises(SystemExit, match="Отпечаток"):
        cli.main([*args, "--apply", digest])
    assert await _snapshot() == ([], [])
    path.write_bytes(_document(2))
    _invoke(capsys, *args, "--apply", digest)
    original = await _snapshot()
    path.write_bytes(_document(1))
    short = _invoke(capsys, *args)
    assert short["newProfiles"] == [] and short["existing"] == 1 and short["totalAfter"] == 2
    _invoke(capsys, *args, "--apply", short["digest"])
    assert await _snapshot() == original
    for number, email in ((1, "other@example.org"), (4, "MEMBER.1+web@example.org")):
        rows = [_profile(3, "new@example.org"), _profile(number, email)]
        path.write_text(json.dumps({"company_id": _COMPANY, "accounts": rows}))
        with pytest.raises(SystemExit, match="Конфликт") as exc:
            cli.main(args)
        assert "@" not in str(exc.value)
        assert await _snapshot() == original
    path.write_bytes(_document(1, _OTHER))
    with pytest.raises(SystemExit, match="другой организации"):
        cli.main(_args(path, _OTHER))
    assert await _snapshot() == original
    path.write_bytes(_document(3))
    extended = _invoke(capsys, *args)
    assert extended["newProfiles"] == [3]
    _invoke(capsys, *args, "--apply", extended["digest"])
    saved, audits = await _snapshot()
    assert saved[:2] == original[0] and len(saved) == 3 and len(audits) == 2


@pytest.mark.asyncio
async def test_competing_transfers_and_rollback_on_write_error(ready, tmp_path, capsys):
    path = tmp_path / "registry.json"
    path.write_bytes(_document(6))
    args = _args(path)
    digest = _invoke(capsys, *args)["digest"]
    args.extend(["--apply", digest])

    def fail_after_flush(*_):
        raise OperationalError("private query", {}, RuntimeError("private-marker"))

    event.listen(Session, "after_flush", fail_after_flush)
    try:
        with pytest.raises(SystemExit, match="Ошибка базы") as exc:
            cli.main(args)
        assert "private" not in str(exc.value)
    finally:
        event.remove(Session, "after_flush", fail_after_flush)
    assert await _snapshot() == ([], [])
    await asyncio.gather(*(asyncio.to_thread(cli.main, args) for _ in range(2)))
    profiles, audits = await _snapshot()
    assert len(profiles) == 6 and len(audits) == 1
    assert "@" not in capsys.readouterr().out


@pytest.mark.parametrize("problem", ["duplicate", "empty", "bad_email", "wrong_org", "extra", "duplicate_key", "link"])
def test_bad_web_registry_fails_before_opening_store(tmp_path, monkeypatch, capsys, problem):
    path = tmp_path / "registry.json"
    data = json.loads(_document(2))
    rows = data["accounts"]
    if problem == "duplicate":
        rows[1]["label"] = rows[0]["label"].strip().lower()
    elif problem == "empty":
        rows.clear()
    elif problem == "bad_email":
        rows[0]["label"] = "private-marker"
    elif problem == "wrong_org":
        data["company_id"] = _OTHER
    elif problem == "extra":
        rows[1]["private-marker"] = 1
    path.write_text(json.dumps(data))
    if problem == "duplicate_key":
        path.write_bytes(b'{"accounts": [],' + path.read_bytes()[1:])
    if problem == "link":
        link = tmp_path / "linked"
        link.symlink_to(path)
        path = link
    monkeypatch.setattr("app.gemini_web_import_cli._engine", lambda *a, **kw: pytest.fail("opened database"))
    with pytest.raises(SystemExit) as exc:
        cli.main(_args(path))
    output = capsys.readouterr()
    assert not output.out
    for marker in ("@", "private-marker", str(path), _OTHER, _BRIDGE):
        assert marker not in str(exc.value) + output.err


def test_web_profile_upgrade_and_guarded_downgrade(tmp_path, monkeypatch, capsys):
    database = tmp_path / "target%20 #1.db"
    url = f"sqlite+aiosqlite:///{database}"
    monkeypatch.setattr(get_settings(), "database_url", url)
    source = tmp_path / "registry.json"
    source.write_bytes(_document(1))
    args = _args(source)
    with pytest.raises(SystemExit, match="не найден"):
        cli.main(args)
    assert not database.exists()
    run_upgrade(url, COPILOT_USAGE_REVISION, bootstrap_legacy=False)
    with pytest.raises(SystemExit, match="схему"):
        cli.main(args)
    assert run_upgrade(url, GEMINI_WEB_REVISION, bootstrap_legacy=False).current_revision == GEMINI_WEB_REVISION
    command.downgrade(_build_alembic_config(url), COPILOT_USAGE_REVISION)
    with closing(sqlite3.connect(database)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='gemini_web_profiles'").fetchall()
    run_upgrade(url, "head", bootstrap_legacy=False)
    assert check_schema_drift(url) == ()
    before = database.read_bytes()
    digest = _invoke(capsys, *args)["digest"]
    assert database.read_bytes() == before
    _invoke(capsys, *args, "--apply", digest)
    with pytest.raises(RuntimeError, match="discard imported Gemini Web profiles"):
        command.downgrade(_build_alembic_config(url), COPILOT_USAGE_REVISION)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT number FROM gemini_web_profiles").fetchall() == [(1,)]
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
