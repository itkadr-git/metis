from __future__ import annotations

import asyncio

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.import_parser import parse
from app.modules.autologin.local.importer import LocalAutologinImporter
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

pytestmark = pytest.mark.unit

SECRET = "JBSWY3DPEHPK3PXP"


def _store(tmp_path) -> LocalAutologinStore:
    return LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))


def test_grok_records_parse_without_a_secret() -> None:
    recs, errs = parse("a@x.org;pw1\nb@x.org:pw2", require_totp=False)
    assert errs == []
    assert [(r["email"], r["password"], r["totp_secret"]) for r in recs] == [
        ("a@x.org", "pw1", ""),
        ("b@x.org", "pw2", ""),
    ]


def test_grok_records_accept_an_optional_secret() -> None:
    recs, errs = parse(f"a@x.org;pw1;{SECRET}", require_totp=False)
    assert errs == []
    assert recs[0]["totp_secret"] == SECRET


def test_grok_two_line_format_keeps_the_secret_line_when_it_is_base32() -> None:
    recs, errs = parse(f"a@x.org:pw1\n{SECRET}", require_totp=False)
    assert errs == []
    assert [(r["email"], r["password"], r["totp_secret"]) for r in recs] == [("a@x.org", "pw1", SECRET)]


def test_grok_two_line_format_parses_the_record_without_a_secret() -> None:
    # The second line is not a secret and not another record: the first record
    # still parses without a secret, and the stray line is reported by line.
    recs, errs = parse("a@x.org:pw1\nnote #1", require_totp=False)
    assert [(r["email"], r["password"], r["totp_secret"]) for r in recs] == [("a@x.org", "pw1", "")]
    assert [err["line"] for err in errs] == [2]


def test_openai_still_requires_three_fields() -> None:
    recs, errs = parse("a@x.org;pw1")
    assert recs == []
    assert errs and "три поля" in errs[0]["reason"]


def test_grok_custom_separators_allow_an_empty_secret() -> None:
    recs, errs = parse(
        f"a@x.org => pw1 :: {SECRET}||b@x.org => pw2",
        require_totp=False,
        email_password_separator="=>",
        password_totp_separator="::",
        record_separator="||",
    )
    assert errs == []
    assert [(r["email"], r["totp_secret"]) for r in recs] == [("a@x.org", SECRET), ("b@x.org", "")]


def test_import_creates_grok_records_with_the_provider(tmp_path) -> None:
    store = _store(tmp_path)
    importer = LocalAutologinImporter(store)
    result = importer.import_batch("a@x.org;pw1", provider="grok")
    assert result["created"] == 1 and result["errors"] == []
    n = result["items"][0]["n"]
    assert store.account_provider(n) == "grok"
    assert store.credentials_complete(n) is True
    credentials = store.load_credentials(n)
    assert credentials["email"] == "a@x.org" and credentials["password"] == "pw1"
    assert "totp_secret" not in credentials
    assert store.queue_position(n) is not None


def test_import_of_a_matching_grok_record_keeps_optional_secret(tmp_path) -> None:
    store = _store(tmp_path)
    importer = LocalAutologinImporter(store)
    first = importer.import_batch("a@x.org;pw1", provider="grok")
    n = first["items"][0]["n"]
    second = importer.import_batch(f"a@x.org;pw1;{SECRET}", provider="grok")
    assert second["errors"] == []
    assert store.account_provider(n) == "grok"
    assert store.load_credentials(n)["totp_secret"] == SECRET


def test_import_conflicts_on_an_existing_record_of_another_provider(tmp_path) -> None:
    store = _store(tmp_path)
    importer = LocalAutologinImporter(store)
    openai_first = importer.import_batch(f"a@x.org;pw1;{SECRET}", provider="openai")
    n = openai_first["items"][0]["n"]
    assert store.account_provider(n) == "openai"

    with pytest.raises(LocalAutologinConflictError, match="openai.*grok"):
        importer.import_batch("a@x.org;pw1", provider="grok")
    assert store.account_provider(n) == "openai"


def test_import_conflicts_in_both_directions(tmp_path) -> None:
    store = _store(tmp_path)
    importer = LocalAutologinImporter(store)
    grok_first = importer.import_batch("a@x.org;pw1", provider="grok")
    n = grok_first["items"][0]["n"]
    with pytest.raises(LocalAutologinConflictError, match="grok.*openai"):
        importer.import_batch(f"a@x.org;pw1;{SECRET}", provider="openai")
    assert store.account_provider(n) == "grok"


def test_import_refuses_an_unknown_provider(tmp_path) -> None:
    store = _store(tmp_path)
    importer = LocalAutologinImporter(store)
    with pytest.raises(ValueError, match="provider"):
        importer.import_batch("a@x.org;pw1;secret", provider="undeclared")


def test_local_client_passes_provider_through_and_exposes_it(tmp_path) -> None:
    from app.modules.autologin.local.client import LocalAutologinClient

    store = _store(tmp_path)
    store.create_account("legacy@example.org")
    client = LocalAutologinClient(store)

    result = asyncio.run(
        client.request("POST", "/accounts/import", payload={"text": "a@x.org;pw1", "provider": "grok"})
    )
    assert result["created"] == 1
    n = result["items"][0]["n"]
    assert store.account_provider(n) == "grok"

    accounts = asyncio.run(client.request("GET", "/accounts"))["accounts"]
    by_n = {account["n"]: account for account in accounts}
    assert by_n[n]["provider"] == "grok"
    assert by_n[store.list_accounts()[0]["n"]]["provider"] == "openai"


def test_cursor_import_preserves_other_provider_records(tmp_path) -> None:
    store = _store(tmp_path)
    importer = LocalAutologinImporter(store)
    for provider in ("grok", "github_copilot", "cursor"):
        result = importer.import_batch(f"{provider}@example.org;pw1", provider=provider)
        n = result["items"][0]["n"]
        assert store.account_provider(n) == provider
        assert store.credentials_complete(n)
    with pytest.raises(LocalAutologinConflictError, match="github_copilot.*cursor"):
        importer.import_batch("github_copilot@example.org;pw2", provider="cursor")
    assert store.load_credentials(2)["password"] == "pw1"


def test_gemini_records_parse_without_a_secret() -> None:
    recs, errs = parse("a@x.org;pw1\nb@x.org:pw2", require_totp=False)
    assert errs == []
    assert [(r["email"], r["password"], r["totp_secret"]) for r in recs] == [
        ("a@x.org", "pw1", ""),
        ("b@x.org", "pw2", ""),
    ]


def test_gemini_records_accept_an_optional_secret() -> None:
    recs, errs = parse(f"a@x.org;pw1;{SECRET}", require_totp=False)
    assert errs == []
    assert recs[0]["totp_secret"] == SECRET


def test_import_creates_gemini_records_with_the_provider(tmp_path) -> None:
    store = _store(tmp_path)
    importer = LocalAutologinImporter(store)
    result = importer.import_batch("a@x.org;pw1", provider="gemini")
    assert result["created"] == 1 and result["errors"] == []
    n = result["items"][0]["n"]
    assert store.account_provider(n) == "gemini"
    assert store.credentials_complete(n) is True
    credentials = store.load_credentials(n)
    assert credentials["email"] == "a@x.org" and credentials["password"] == "pw1"
    assert "totp_secret" not in credentials
    assert store.queue_position(n) is not None


def test_import_conflicts_between_gemini_and_cursor(tmp_path) -> None:
    store = _store(tmp_path)
    importer = LocalAutologinImporter(store)
    first = importer.import_batch("a@x.org;pw1", provider="cursor")
    n = first["items"][0]["n"]
    with pytest.raises(LocalAutologinConflictError, match="cursor.*gemini"):
        importer.import_batch("a@x.org;pw1", provider="gemini")
    assert store.account_provider(n) == "cursor"


def test_import_creates_antigravity_records_with_the_provider(tmp_path) -> None:
    from app.modules.autologin.local.importer import LocalAutologinImporter
    from app.modules.autologin.local.store import LocalAutologinStore

    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    importer = LocalAutologinImporter(store)
    result = importer.import_batch("a@x.org;pw1\nb@x.org;pw2", provider="antigravity")
    assert result["created"] == 2
    assert store.account_provider(result["items"][0]["n"]) == "antigravity"
    for n in (result["items"][0]["n"], result["items"][1]["n"]):
        assert store.credentials_complete(n) is True
        credentials = store.load_credentials(n)
        assert "totp_secret" not in credentials
    # The conflict rule keeps protecting existing records of other providers.
    openai_n = store.create_account("c@x.org")
    store.save_credentials(openai_n, email="c@x.org", password="pw3", totp_secret=SECRET)
    with pytest.raises(LocalAutologinConflictError, match="openai.*antigravity"):
        importer.import_batch("c@x.org;pw3", provider="antigravity")
    assert store.account_provider(openai_n) == "openai"
