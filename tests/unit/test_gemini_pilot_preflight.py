from __future__ import annotations

import json
import socket
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.engine import make_url

from app import cli, gemini_pilot
from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug
from app.core.config.settings import get_settings
from app.db import session
from tests.fixtures.fake_idp import CLIENT_SECRET

pytestmark = pytest.mark.unit


@pytest.fixture
def installation(tmp_path: Path, monkeypatch):
    root = tmp_path / "gemini-pilot"
    root.mkdir(mode=0o700)
    key = root / "encryption.key"
    key.touch(mode=0o600)
    database = root / "store.db"
    config = tmp_path / "approval.json"
    approval = {
        "clientId": "fixture.apps.googleusercontent.com",
        "clientSecret": CLIENT_SECRET,
        "redirectUri": "https://metis.example.org/api/provider-accounts/gemini/auth/callback",
        "operatorId": "chosen-admin",
        "subject": "approved-subject",
        "project": "selected-project",
        "label": "Private test group",
        "billing": "free_tier",
        "models": ["gemini-2.5-flash"],
        "expiresAt": int(time.time()) + 600,
        "egress": "default_pool",
    }
    config.touch(mode=0o600)
    config.write_text(json.dumps(approval), encoding="utf-8")
    with closing(sqlite3.connect(database)) as db, db:
        db.executescript(
            "CREATE TABLE dashboard_settings (id INTEGER PRIMARY KEY, local_login_policy TEXT);"
            "INSERT INTO dashboard_settings VALUES (1, 'enabled');"
            "CREATE TABLE dashboard_users (id TEXT PRIMARY KEY, role_id TEXT, status TEXT,"
            " must_change_password INTEGER, password_hash TEXT, is_break_glass INTEGER, totp_secret_encrypted BLOB);"
        )
        db.executemany(
            "INSERT INTO dashboard_users VALUES (?, ?, 'active', 0, 'synthetic-hash', ?, ?)",
            [
                (name, PRESET_ROLE_IDS[PresetRoleSlug.ADMIN], emergency, factor)
                for name, emergency, factor in (("chosen-admin", 0, None), ("other-admin", 1, b"synthetic-factor"))
            ],
        )
    settings = get_settings()
    monkeypatch.setattr(settings, "data_dir", root)
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{database}")
    monkeypatch.setattr(settings, "encryption_key_file", key)
    monkeypatch.setattr(settings, "database_migrate_on_startup", False)
    monkeypatch.setattr(settings, "autologin_backend", "connector")
    monkeypatch.setattr(session, "engine", SimpleNamespace(url=make_url(settings.database_url)))

    def forbidden(*args, **kwargs):
        pytest.fail("local checks must not contact a service or launch the server")

    monkeypatch.setattr(cli, "_run_server", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "bind", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    return config, database


def _set(database: Path, sql: str, *args: object) -> None:
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(sql, args)


def _refused(action: str, config: Path, stage: str, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        gemini_pilot.main([action, "--config", str(config)])
    out, err = capsys.readouterr()
    assert out == err == ""
    message = str(exc.value)
    assert len(message.splitlines()) == 1 and stage in message.lower()
    values = (str(config.parent), "chosen-admin", "other-admin", "synthetic-hash", "synthetic-factor", CLIENT_SECRET)
    for private in values:
        assert private not in message


@pytest.mark.parametrize("action", ["preflight", "serve"])
@pytest.mark.parametrize("designated,with_factor", [(False, False), (True, False), (False, True)])
def test_only_the_permitted_operator_can_qualify(installation, capsys, action, designated, with_factor):
    config, database = installation
    _set(database, "UPDATE dashboard_settings SET local_login_policy='break_glass_only'")
    _set(
        database,
        "UPDATE dashboard_users SET is_break_glass=?, totp_secret_encrypted=? WHERE id='chosen-admin'",
        designated,
        b"synthetic-factor" if with_factor else None,
    )
    _refused(action, config, "аварийн", capsys)


@pytest.mark.parametrize("policy", ["enabled", "admins_only", "break_glass_only"])
def test_preflight_is_local_and_serve_rechecks_eligibility(installation, capsys, policy):
    config, database = installation
    _set(database, "UPDATE dashboard_settings SET local_login_policy=?", policy)
    if policy == "break_glass_only":
        _set(
            database,
            "UPDATE dashboard_users SET is_break_glass=1, totp_secret_encrypted=? WHERE id='chosen-admin'",
            b"synthetic-factor",
        )
    before = database.read_bytes()
    gemini_pilot.main(["preflight", "--config", str(config)])
    out, err = capsys.readouterr()
    assert json.loads(out) == {"status": "local_checks_passed", "billing": "free_tier", "models": 1}
    assert err == "" and database.read_bytes() == before
    _set(database, "UPDATE dashboard_users SET must_change_password=1 WHERE id='chosen-admin'")
    _refused("serve", config, "администратор", capsys)


@pytest.mark.parametrize(
    "statement,stage",
    [
        ("DELETE FROM dashboard_settings", "политик"),
        ("UPDATE dashboard_settings SET local_login_policy='unknown'", "политик"),
        ("DROP TABLE dashboard_settings", "хранилищ"),
        ("DELETE FROM dashboard_users WHERE id='chosen-admin'", "администратор"),
        ("UPDATE dashboard_users SET password_hash=''", "администратор"),
        ("UPDATE dashboard_users SET password_hash=NULL", "администратор"),
        ("UPDATE dashboard_users SET status='disabled'", "администратор"),
        ("UPDATE dashboard_users SET role_id='viewer'", "администратор"),
    ],
)
def test_incomplete_installation_refuses_before_launch(installation, capsys, statement, stage):
    config, database = installation
    _set(database, statement)
    for action in ("preflight", "serve"):
        _refused(action, config, stage, capsys)


def test_preflight_does_not_create_missing_storage(installation, capsys):
    config, database = installation
    database.unlink()
    _refused("preflight", config, "хранилищ", capsys)
    assert not database.exists()
