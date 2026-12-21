from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.copilot_worker import copilot_account_key_for
from app.modules.autologin.local.store import LocalAutologinStore

pytestmark = pytest.mark.unit

EMAIL = "first@example.org"
PASSWORD = "test-password-not-a-real-credential"
SECRET = "JBSWY3DPEHPK3PXP"


def _store(tmp_path) -> LocalAutologinStore:
    return LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))


def _strip_provider(store: LocalAutologinStore, n: int) -> None:
    """Rewind a record to the pre-provider registry shape (legacy records)."""
    registry_path = store.root / "registry.json"
    registry = json.loads(registry_path.read_text())
    registry["accounts"][str(n)].pop("provider", None)
    registry_path.write_text(json.dumps(registry))


def test_openai_records_keep_the_original_completeness_rule(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL)
    assert store.account_provider(n) == "openai"
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    assert store.credentials_complete(n) is False
    store.save_credentials(n, totp_secret=SECRET)
    assert store.credentials_complete(n) is True


def test_github_copilot_records_need_only_email_and_password(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL, provider="github_copilot")
    assert store.account_provider(n) == "github_copilot"
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    assert store.credentials_complete(n) is True
    # The claim gate accepts the record without a TOTP secret.
    attempt = store.claim_attempt(n, manual=True)
    assert attempt["n"] == n
    store.finish_attempt(n, attempt["attempt_id"], status="failed", step="cancelled")


def test_unknown_provider_is_refused(tmp_path) -> None:
    store = _store(tmp_path)
    with pytest.raises(ValueError, match="provider"):
        store.create_account(EMAIL, provider="grok")


def test_legacy_records_without_a_provider_default_to_openai(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL)
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    _strip_provider(store, n)
    assert store.account_provider(n) == "openai"
    # The OpenAI completeness rule still demands the TOTP secret.
    assert store.credentials_complete(n) is False
    store.save_credentials(n, totp_secret=SECRET)
    assert store.credentials_complete(n) is True


def test_onboarding_marker_carries_the_provider_link(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL, provider="github_copilot")
    store.request_onboarding(n)
    store.mark_onboarding(
        n,
        "done",
        provider="github_copilot",
        provider_account_key=copilot_account_key_for(n),
    )
    marker = store.view_onboarding(n)
    assert marker is not None and marker["state"] == "done"
    assert marker["provider"] == "github_copilot"
    assert marker["provider_account_key"] == copilot_account_key_for(n)
    # The link survives a later failed marker update.
    store.mark_onboarding(n, "failed", error="Probe")
    marker = store.view_onboarding(n)
    assert marker is not None and marker["state"] == "failed"
    assert marker["provider"] == "github_copilot"
    assert marker["provider_account_key"] == copilot_account_key_for(n)


def test_chatgpt_markers_keep_their_legacy_shape(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL)
    store.request_onboarding(n)
    legacy = store.mark_onboarding(n, "done", account_id="account-1")
    assert legacy == {
        "state": "done",
        "account_id": "account-1",
        "updated": legacy["updated"],
        "error": None,
    }
