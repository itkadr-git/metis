from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet

from app.core.crypto import TokenEncryptor
from app.modules.autologin.local.sms_autopilot import LocalAccountPort
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore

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


def test_grok_records_need_only_email_and_password(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL, provider="grok")
    assert store.account_provider(n) == "grok"
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    assert store.credentials_complete(n) is True
    attempt = store.claim_attempt(n, manual=True)
    assert attempt["n"] == n
    store.finish_attempt(n, attempt["attempt_id"], status="failed", step="cancelled")


def test_grok_claim_hint_names_email_and_password_without_totp(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL, provider="grok")
    store.save_credentials(n, email=EMAIL)
    with pytest.raises(ValueError, match="пароль"):
        store.claim_attempt(n, manual=True)


def test_unknown_provider_is_refused(tmp_path) -> None:
    store = _store(tmp_path)
    with pytest.raises(ValueError, match="provider"):
        store.create_account(EMAIL, provider="github_copilot")


def test_legacy_records_without_a_provider_default_to_openai(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL)
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    _strip_provider(store, n)
    assert store.account_provider(n) == "openai"
    assert store.credentials_complete(n) is False
    store.save_credentials(n, totp_secret=SECRET)
    assert store.credentials_complete(n) is True


def test_corrupt_provider_fails_closed_instead_of_using_chatgpt(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL, provider="grok")
    registry_path = store.root / "registry.json"
    registry = json.loads(registry_path.read_text())
    registry["accounts"][str(n)]["provider"] = "unknown"
    registry_path.write_text(json.dumps(registry))
    with pytest.raises(ValueError, match="provider"):
        store.account_provider(n)


@pytest.mark.parametrize("provider", [None, "", [], "unknown", "github_copilot"])
def test_only_an_absent_provider_key_can_default_to_openai(tmp_path, provider) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL)
    registry_path = store.root / "registry.json"
    registry = json.loads(registry_path.read_text())
    registry["accounts"][str(n)]["provider"] = provider
    registry_path.write_text(json.dumps(registry))
    with pytest.raises(ValueError, match="provider"):
        store.account_provider(n)
    with pytest.raises(ValueError, match="provider"):
        store.enqueue(n)
    assert not (store.root / "queue.json").exists()


async def test_foreign_lease_keeps_its_slot_but_cannot_receive_local_input(tmp_path) -> None:
    store = _store(tmp_path)
    archived = store.create_account("archived", provider="grok")
    local = store.create_account("supported", provider="grok")
    for n in (archived, local):
        store.save_credentials(n, email=EMAIL, password=PASSWORD)
    store.claim_attempt(archived, manual=True)
    store.save_state(archived, state="need_sms_code")
    port = LocalAccountPort(store)
    active = port.current_account()
    assert active is not None
    registry_path = store.root / "registry.json"
    registry = json.loads(registry_path.read_text())
    registry["accounts"][str(archived)]["provider"] = "gemini"
    registry_path.write_text(json.dumps(registry))
    assert port.current_account() is None
    assert not await port.submit_code(active, "000000")
    assert store.take_inbox(archived, "sms_code") is None
    with pytest.raises(LocalAutologinConflictError):
        store.claim_attempt(local, manual=True)


def test_inactive_provider_commands_are_retained_without_consuming_their_inputs(tmp_path) -> None:
    store = _store(tmp_path)
    archived = store.create_account("archived")
    local = store.create_account("supported")
    first = store.request_sms_control(archived, "retry")
    second = store.request_sms_control(local, "retry")
    registry_path = store.root / "registry.json"
    registry = json.loads(registry_path.read_text())
    registry["accounts"][str(archived)]["provider"] = "github_copilot"
    registry_path.write_text(json.dumps(registry))
    assert [item["id"] for item in store.take_sms_commands()] == [second["id"]]
    assert store.take_sms_commands() == []
    commands = json.loads((store.root / "sms" / "commands.json").read_text())
    assert [item["id"] for item in commands["commands"]] == [first["id"]]


def test_provider_of_an_existing_record_is_never_silently_changed(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL, provider="grok")
    store.save_credentials(n, email=EMAIL, password=PASSWORD)
    # The store exposes no provider rewrite: re-saving credentials and state
    # keeps the record's provider key untouched.
    store.save_credentials(n, password="another-test-password-not-real")
    store.save_state(n, failures=0)
    assert store.account_provider(n) == "grok"


def test_grok_onboarding_marker_carries_the_provider_link(tmp_path) -> None:
    store = _store(tmp_path)
    n = store.create_account(EMAIL, provider="grok")
    store.request_onboarding(n)
    store.mark_onboarding(n, "done", provider="grok", provider_account_key="subject-1")
    marker = store.view_onboarding(n)
    assert marker is not None
    assert marker["provider"] == "grok"
    assert marker["provider_account_key"] == "subject-1"
    # A ChatGPT marker keeps its original shape.
    m = store.create_account("second@example.org")
    store.request_onboarding(m)
    store.mark_onboarding(m, "done", account_id="acc-1")
    chatgpt_marker = store.view_onboarding(m)
    assert chatgpt_marker is not None
    assert "provider" not in chatgpt_marker
    assert chatgpt_marker["account_id"] == "acc-1"
