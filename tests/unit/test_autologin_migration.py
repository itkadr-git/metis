"""Offline legacy chatgpt-pool -> LocalAutologinStore migration."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.store import LocalAutologinStore
from app.modules.autologin.migration import (
    MIGRATION_FILE,
    AutologinMigration,
    AutologinMigrationError,
    main,
)

pytestmark = pytest.mark.unit

_PASSWORD = "legacy-password-not-real-1"
_KEEPER_PASSWORD = "keeper-password-not-real-2"
_SECRET = "JBSWY3DPEHPK3PXP"
_SECRET_B = "MFRGGZDFMZTWQ2LK"
_REFRESH = "1//" + "a" * 40
_ONLINESIM_KEY = "onlinesim-key-not-real-9"
_SECRETS = (
    _PASSWORD.encode(),
    _KEEPER_PASSWORD.encode(),
    _SECRET.encode(),
    _SECRET_B.encode(),
    _REFRESH.encode(),
    _ONLINESIM_KEY.encode(),
)


def _store(tmp_path: Path) -> LocalAutologinStore:
    return LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))


def _creds(
    email: str,
    *,
    password: str = _PASSWORD,
    secret: str = _SECRET,
    refresh: str | None = _REFRESH,
) -> dict[str, str]:
    data = {"email": email, "password": password, "totp_secret": secret}
    if refresh is not None:
        data["refresh_token"] = refresh
    return data


def write_legacy(
    base: Path,
    *,
    accounts: list[tuple[int, str]],
    creds: dict[int, dict[str, Any] | bytes] | None = None,
    states: dict[int, dict[str, Any]] | None = None,
    queue: list[int] | None = None,
    inboxes: dict[int, dict[str, str]] | None = None,
    sms_settings: dict[str, Any] | None = None,
    sms_links: list[dict[str, str]] | None = None,
    keep_profiles: tuple[int, ...] = (),
) -> Path:
    (base / "creds").mkdir(parents=True)
    (base / "auto").mkdir(parents=True)
    (base / "accounts.list").write_text("".join(f"{n}\t{label}\n" for n, label in accounts), encoding="utf-8")
    for n, data in (creds or {}).items():
        if isinstance(data, bytes):
            (base / "creds" / f"acc{n}.json").write_bytes(data)
        else:
            (base / "creds" / f"acc{n}.json").write_text(json.dumps(data), encoding="utf-8")
    for n, data in (states or {}).items():
        (base / "auto" / f"acc{n}.json").write_text(json.dumps(data), encoding="utf-8")
    if queue is not None:
        items = [{"n": n, "added": 1000.0 + position} for position, n in enumerate(queue)]
        (base / "auto" / "queue.json").write_text(json.dumps({"items": items, "last_start": 900.0}), encoding="utf-8")
    for n, data in (inboxes or {}).items():
        (base / "creds" / f"acc{n}.inbox.json").write_text(json.dumps(data), encoding="utf-8")
    if sms_settings is not None:
        (base / "auto" / "sms_settings.json").write_text(json.dumps(sms_settings), encoding="utf-8")
    if sms_links is not None:
        (base / "auto" / "sms_links.json").write_text(json.dumps({"links": sms_links}), encoding="utf-8")
    for n in keep_profiles:
        marker = base / "browser" / f"acc{n}" / ".keep-profile"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("")
    return base


def tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def target_plaintext(root: Path) -> bytes:
    return b"".join(
        path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file() and not path.name.endswith(".enc")
    )


def target_everything(root: Path) -> bytes:
    return b"".join(path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file())


def test_preview_counts_without_secret_values(tmp_path: Path) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(1, "one@example.org"), (2, "partial@example.org"), (3, "three@example.org")],
        creds={
            1: _creds("one@example.org"),
            2: _creds("partial@example.org", secret=""),
            3: b"{not json",
        },
        states={1: {"state": "need_phone", "step": "phone"}},
        queue=[1],
        inboxes={1: {"phone": "+7 900 123-45-67"}},
        sms_settings={"provider": "onlinesim", "onlinesim_key": _ONLINESIM_KEY, "onlinesim_country": "27"},
        keep_profiles=(2,),
    )
    report = AutologinMigration(base, _store(tmp_path)).preview()

    assert report["accounts"] == 3
    assert report["lines_malformed"] == 0
    counts = report["counts"]
    assert counts["with_credentials"] == 2
    assert counts["credentials_complete"] == 1
    assert counts["credentials_malformed"] == 1
    assert counts["refresh_tokens"] == 2
    assert counts["queued"] == 1
    assert counts["legacy_active"] == 1
    assert counts["inbox_values"] == 1
    assert counts["keep_profiles"] == 1
    assert report["sms_settings"] == {"present": True, "provider": "onlinesim", "onlinesim_key": True}
    assert report["sms_links"] == {"present": False, "total": 0, "free": 0}
    rendered = json.dumps(report, ensure_ascii=False)
    for secret in _SECRETS:
        assert secret not in rendered.encode()
    assert "+7 900 123-45-67" not in rendered
    fields = {record["n"]: record for record in report["records"]}
    assert fields[1]["complete"] and fields[1]["queued"] and fields[1]["state"] == "need_phone"
    assert fields[2]["complete"] is False and fields[2]["keep_profile"] is True
    assert fields[3]["credentials"] == "malformed"


def test_apply_encrypts_credentials_and_marks_queue_and_onboarding(tmp_path: Path) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(1, "one@example.org"), (2, "two@example.org")],
        creds={1: _creds("one@example.org"), 2: _creds("two@example.org", refresh=None)},
        queue=[2, 1],
    )
    store = _store(tmp_path)
    result = AutologinMigration(base, store).apply()

    assert result["created"] == 2
    assert result["credentials_saved"] == 2
    assert result["queued"] == 2
    assert result["onboarding_pending"] == 2
    assert result["errors"] == []
    first, second = store.list_accounts()
    assert [first["email"], second["email"]] == ["one@example.org", "two@example.org"]
    assert store.queue_position(first["n"]) == (2, 2)
    assert store.queue_position(second["n"]) == (1, 2)
    assert store.load_credentials(first["n"])["password"] == _PASSWORD
    assert store.load_credentials(first["n"])["refresh_token"] == _REFRESH
    first_marker = store.view_onboarding(first["n"])
    second_marker = store.view_onboarding(second["n"])
    assert first_marker is not None and first_marker["state"] == "pending"
    assert second_marker is not None and second_marker["state"] == "pending"
    encrypted = (store.root / "credentials" / f"acc{first['n']}.enc").read_bytes()
    assert _PASSWORD.encode() not in encrypted and _SECRET.encode() not in encrypted
    assert _PASSWORD.encode() not in target_plaintext(store.root)
    for secret in _SECRETS:
        assert secret not in target_everything(store.root)
    manifest = json.loads((store.root / MIGRATION_FILE).read_text(encoding="utf-8"))
    assert manifest["accounts"]["1"]["n"] == first["n"]
    assert manifest["accounts"]["2"]["n"] == second["n"]


def test_duplicate_rerun_is_idempotent(tmp_path: Path) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(1, "one@example.org"), (2, "two@example.org")],
        creds={1: _creds("one@example.org"), 2: _creds("two@example.org", refresh=None)},
        states={1: {"state": "failed", "failures": 2, "error": "вход не удался"}},
        queue=[1],
        inboxes={1: {"sms_code": "1234"}},
    )
    store = _store(tmp_path)
    migration = AutologinMigration(base, store)
    migration.apply()
    manifest_before = json.loads((store.root / MIGRATION_FILE).read_text(encoding="utf-8"))["accounts"]
    target = store.list_accounts()[0]["n"]
    credentials_before = store.load_credentials(target)
    state_before = store.load_state(target)
    inbox_before = (store.root / "inbox" / f"acc{target}.enc").read_bytes()

    second_run = migration.apply()

    assert second_run["created"] == 0
    assert second_run["linked"] == 0
    assert second_run["reused"] == 2
    assert second_run["credentials_saved"] == 0
    assert second_run["credentials_filled"] == 0
    assert second_run["state_migrated"] == 0
    assert second_run["onboarding_pending"] == 0
    assert second_run["inbox_values"] == 0
    assert second_run["queued"] == 1
    assert second_run["errors"] == []
    manifest_after = json.loads((store.root / MIGRATION_FILE).read_text(encoding="utf-8"))["accounts"]
    assert manifest_after == manifest_before
    assert store.load_credentials(target) == credentials_before
    assert store.load_state(target)["failures"] == 2
    assert (store.root / "inbox" / f"acc{target}.enc").read_bytes() == inbox_before
    assert store.take_inbox(target, "sms_code") == "1234"
    assert state_before["state"] == "failed"


def test_existing_record_is_linked_and_not_overwritten(tmp_path: Path) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(5, "link@example.org")],
        creds={5: _creds("link@example.org", password="legacy-replacement-not-real-3")},
    )
    store = _store(tmp_path)
    existing = store.create_account("link@example.org")
    store.set_account_email(existing, "link@example.org")
    store.save_credentials(existing, email="link@example.org", password=_KEEPER_PASSWORD)

    result = AutologinMigration(base, store).apply()

    assert result["created"] == 0
    assert result["linked"] == 1
    assert result["credentials_filled"] == 1
    assert len(store.list_accounts()) == 1
    credentials = store.load_credentials(existing)
    assert credentials["password"] == _KEEPER_PASSWORD
    assert credentials["totp_secret"] == _SECRET
    linked = store.get_account(existing)
    assert linked is not None and linked["email"] == "link@example.org"


def test_active_legacy_state_becomes_parked_and_state_is_preserved(tmp_path: Path) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(1, "one@example.org"), (2, "two@example.org")],
        creds={1: _creds("one@example.org"), 2: _creds("two@example.org", refresh=None)},
        states={
            1: {"state": "running", "step": "password", "failures": 1, "last_attempt": 1234.5, "error": "окно закрыто"},
            2: {"state": "done", "failures": 0, "last_attempt": 900.0},
        },
    )
    store = _store(tmp_path)
    result = AutologinMigration(base, store).apply()

    assert result["state_migrated"] == 2
    first = store.load_state(store.list_accounts()[0]["n"])
    assert first["state"] == "parked"
    assert first["step"] == "password"
    assert first["failures"] == 1
    assert first["last_attempt"] == 1234.5
    assert first["error"] == "окно закрыто"
    second = store.load_state(store.list_accounts()[1]["n"])
    assert "state" not in second
    assert second["last_attempt"] == 900.0
    assert store.is_active(store.list_accounts()[0]["n"]) is False


def test_malformed_records_are_counted_without_leaking_values(tmp_path: Path) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(1, "one@example.org"), (3, "three@example.org")],
        creds={
            1: b"{not json",
            3: _creds("three@example.org", secret="not-base32!!"),
        },
    )
    (base / "accounts.list").write_text(
        (base / "accounts.list").read_text(encoding="utf-8") + "broken-line\n", encoding="utf-8"
    )
    store = _store(tmp_path)
    migration = AutologinMigration(base, store)
    preview = migration.preview()
    assert preview["accounts"] == 2
    assert preview["lines_malformed"] == 1
    assert preview["counts"]["credentials_malformed"] == 1

    result = migration.apply()

    assert result["accounts"] == 2
    assert result["credentials_rejected"] == 2
    reasons = " | ".join(entry["reason"] for entry in result["errors"])
    assert "не читаются" in reasons
    assert "base32" in reasons
    assert len(store.list_accounts()) == 2
    assert store.load_credentials(store.list_accounts()[1]["n"]) == {}
    rendered = json.dumps(result, ensure_ascii=False)
    for secret in _SECRETS:
        assert secret not in rendered.encode()


def test_apply_never_writes_the_legacy_base(tmp_path: Path) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(1, "one@example.org")],
        creds={1: _creds("one@example.org")},
        queue=[1],
        inboxes={1: {"phone": "+7 900 123-45-67"}},
        sms_settings={"provider": "manual"},
        keep_profiles=(1,),
    )
    before = tree_digest(base)
    store = _store(tmp_path)

    AutologinMigration(base, store).apply()

    assert tree_digest(base) == before


def test_legacy_migration_never_merges_into_a_grok_record(tmp_path: Path) -> None:
    email = "linked@example.org"
    base = write_legacy(tmp_path / "legacy", accounts=[(1, email)], creds={1: _creds(email)}, queue=[1])
    store = _store(tmp_path)
    other = store.create_account(email, provider="grok")
    store.set_account_email(other, email)
    store.save_credentials(other, email=email, password=_KEEPER_PASSWORD)
    ciphertext = store.root / "credentials" / f"acc{other}.enc"
    original = ciphertext.read_bytes()
    migration = AutologinMigration(base, store)
    result = migration.apply()
    assert result["linked"] == 0
    assert result["created"] == 1
    assert store.queue_position(other) is None
    assert store.view_onboarding(other) is None
    assert "totp_secret" not in store.load_credentials(other)
    assert store.account_provider(store.queue_items()[0]["n"]) == "openai"

    manifest_path = store.root / MIGRATION_FILE
    manifest = json.loads(manifest_path.read_text())
    manifest["accounts"]["1"] = {"n": other}
    manifest_path.write_text(json.dumps(manifest))
    previous = tree_digest(store.root / "credentials")
    assert ciphertext.read_bytes() == original
    rerun = migration.apply()
    assert rerun["reused"] == 0
    assert rerun["skipped"][0]["target"] == other
    assert tree_digest(store.root / "credentials") == previous
    assert store.queue_position(other) is None
    assert store.view_onboarding(other) is None


def test_purged_target_number_is_not_reused(tmp_path: Path) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(1, "one@example.org"), (2, "two@example.org")],
        creds={1: _creds("one@example.org"), 2: _creds("two@example.org", refresh=None)},
    )
    store = _store(tmp_path)
    migration = AutologinMigration(base, store)
    migration.apply()
    purged = store.list_accounts()[0]["n"]
    store.purge(purged)

    rerun = migration.apply()

    assert rerun["purged"] == 1
    assert rerun["created"] == 0
    assert [entry["reason"] for entry in rerun["skipped"]] == ["целевая запись удалена; номер не переиспользуется"]
    pinned = json.loads((store.root / MIGRATION_FILE).read_text(encoding="utf-8"))["accounts"]
    assert store.create_account("fresh@example.org") > max(int(entry["n"]) for entry in pinned.values())


def test_overlapping_paths_and_foreign_manifest_are_rejected(tmp_path: Path) -> None:
    base = write_legacy(tmp_path / "pool", accounts=[(1, "one@example.org")], creds={1: _creds("one@example.org")})
    store = _store(tmp_path)
    with pytest.raises(AutologinMigrationError):
        AutologinMigration(store.root, store).apply()
    nested = AutologinMigration(base, LocalAutologinStore(base / "nested", TokenEncryptor(key=Fernet.generate_key())))
    with pytest.raises(AutologinMigrationError):
        nested.apply()

    other = write_legacy(
        tmp_path / "other-pool", accounts=[(1, "other@example.org")], creds={1: _creds("other@example.org")}
    )
    AutologinMigration(base, store).apply()
    with pytest.raises(AutologinMigrationError):
        AutologinMigration(other, store).apply()


def test_sms_settings_and_links_migrate_encrypted(tmp_path: Path) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(1, "one@example.org")],
        creds={1: _creds("one@example.org")},
        sms_settings={
            "provider": "onlinesim",
            "onlinesim_key": _ONLINESIM_KEY,
            "onlinesim_country": "27",
            "yescaptcha_key": "legacy-captcha-key",
        },
        sms_links=[{"code": "SPENTCODE1", "status": "used"}, {"code": "FREECODE22", "status": "free"}],
    )
    store = _store(tmp_path)
    migration = AutologinMigration(base, store)
    result = migration.apply()

    assert result["sms_settings"] is True
    assert result["sms_links_added"] == 1
    assert result["sms_links_skipped"] == 1
    view = store.sms_settings_view()
    assert view["provider"] == "onlinesim"
    assert view["onlinesim_key_set"] is True
    assert view["onlinesim_country"] == "27"
    assert view["yescaptcha_key_set"] is True
    assert store.yescaptcha_key() == "legacy-captcha-key"
    counts = store.sms_link_counts()
    assert counts["total"] == 1 and counts["free"] == 1
    assert _ONLINESIM_KEY.encode() not in target_plaintext(store.root)
    assert _ONLINESIM_KEY.encode() not in target_everything(store.root)
    assert b"legacy-captcha-key" not in target_everything(store.root)

    rerun = migration.apply()
    assert rerun["sms_settings"] is False
    assert rerun["sms_links_added"] == 0
    assert store.sms_settings_view()["provider"] == "onlinesim"


def test_missing_source_directory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(AutologinMigrationError):
        AutologinMigration(tmp_path / "absent", _store(tmp_path)).preview()


def test_cli_preview_and_apply_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = write_legacy(
        tmp_path / "pool",
        accounts=[(1, "one@example.org"), (2, "two@example.org")],
        creds={1: _creds("one@example.org"), 2: _creds("two@example.org", refresh=None)},
        queue=[1],
    )
    key_file = tmp_path / "migration.key"
    key = Fernet.generate_key()
    key_file.write_bytes(key)
    key_file.chmod(0o600)
    root = tmp_path / "autologin"

    argv = ["--source", str(base), "--target-root", str(root), "--key-file", str(key_file)]
    assert main(["preview", *argv, "--json"]) == 0
    rendered = capsys.readouterr().out
    preview = json.loads(rendered)
    assert preview["accounts"] == 2
    assert preview["counts"]["credentials_complete"] == 2
    assert main(["preview", *argv]) == 0
    rendered += capsys.readouterr().out
    assert _PASSWORD not in rendered and _SECRET not in rendered
    assert main(["apply", *argv, "--json"]) == 0
    applied = json.loads(capsys.readouterr().out)
    assert applied["created"] == 2
    assert applied["queued"] == 1

    store = LocalAutologinStore(root, TokenEncryptor(key=key))
    target = store.list_accounts()[0]["n"]
    assert store.load_credentials(target)["password"] == _PASSWORD
    assert store.queue_position(target) == (1, 1)
