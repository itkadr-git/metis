from __future__ import annotations

import base64
import json
import stat
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from cryptography.fernet import Fernet

from app.core.config.settings import get_settings
from app.core.crypto import TokenEncryptor
from app.modules.accounts.service import AccountsService
from app.modules.autologin.local.client import LocalAutologinClient
from app.modules.autologin.local.importer import LocalAutologinImporter
from app.modules.autologin.local.onboarding import LocalAutologinOnboarding
from app.modules.autologin.local.store import LocalAutologinConflictError, LocalAutologinStore
from app.modules.autologin.local.supervisor import close_local_autologin_supervisor
from app.modules.autologin.service import AutologinClient, AutologinUpstreamError

pytestmark = pytest.mark.unit

_SECRET = "JBSWY3DPEHPK3PXP"
_PASSWORD = "test-password-not-a-real-credential"


@pytest.fixture
def store(tmp_path):
    return LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))


def test_credentials_are_encrypted_and_registry_ids_are_not_reused(store) -> None:
    first = store.create_account("first@example.org")
    store.save_credentials(first, email="first@example.org", password=_PASSWORD, totp_secret=_SECRET)

    credential_path = store.root / "credentials" / f"acc{first}.enc"
    encrypted = credential_path.read_bytes()
    assert _PASSWORD.encode() not in encrypted
    assert _SECRET.encode() not in encrypted
    assert b"first@example.org" not in encrypted
    assert stat.S_IMODE(credential_path.stat().st_mode) == 0o600
    assert store.load_credentials(first)["password"] == _PASSWORD

    store.purge(first)
    second = store.create_account("second@example.org")
    assert second == first + 1
    assert store.load_credentials(first) == {}


def test_state_queue_and_profiles_survive_a_new_store_instance(store) -> None:
    first = store.create_account("first@example.org")
    second = store.create_account("second@example.org")
    store.save_state(first, state="need_phone", step="phone", failures=1)
    assert store.enqueue(first, now=100) == 1
    assert store.enqueue(second, now=101) == 2
    assert store.enqueue(first, now=102) == 1
    store.keep_profile(second)

    restored = LocalAutologinStore(store.root, store._encryptor)
    updated = restored.load_state(first)["updated"]
    assert restored.load_state(first)["step"] == "phone"
    assert restored.is_active(first, now=updated)
    assert not restored.is_active(first, now=updated + 181)
    assert restored.queue_position(second) == (2, 2)
    assert restored.queue_items()[1]["added"] == 101
    assert restored.browser_dir(second) == restored.root / "browser" / f"acc{second}"
    assert (restored.browser_dir(second) / "profile").is_dir()
    assert (restored.browser_dir(second) / ".keep-profile").is_file()

    restored.remove_from_queue(first)
    assert restored.queue_position(first) is None
    assert restored.queue_position(second) == (1, 1)
    restored.purge(first)
    assert restored.get_account(first) is None
    restored_second = restored.get_account(second)
    assert restored_second is not None
    assert restored_second["n"] == second


def test_onboarding_marker_does_not_reset_completed_work(store) -> None:
    n = store.create_account("first@example.org")
    assert store.request_onboarding(n)["state"] == "pending"
    store.mark_onboarding(n, "done", account_id="account-1")
    assert store.request_onboarding(n)["state"] == "done"
    assert store.view_onboarding(n) == {
        "state": "done",
        "account_id": "account-1",
        "updated": store.view_onboarding(n)["updated"],
        "error": None,
    }


@pytest.mark.asyncio
async def test_onboarding_imports_auth_directly_through_accounts_service(store) -> None:
    n = store.create_account("first@example.org")
    raw = b'{"tokens":{"access_token":"not-a-real-token"}}'
    accounts = SimpleNamespace(
        import_account=AsyncMock(return_value=SimpleNamespace(account_id="account-1", email="imported@example.org"))
    )
    onboarding = LocalAutologinOnboarding(store, cast(AccountsService, accounts))

    result = await onboarding.import_auth(n, raw)

    accounts.import_account.assert_awaited_once_with(raw, reauthorize=True)
    assert result["state"] == "done"
    assert result["account_id"] == "account-1"
    assert store.get_account(n)["email"] == "imported@example.org"
    marker_raw = (store.root / "onboarding" / f"acc{n}.json").read_bytes()
    assert b"not-a-real-token" not in marker_raw
    assert b"access_token" not in marker_raw


@pytest.mark.asyncio
async def test_onboarding_failure_is_retryable_and_contains_only_error_type(store) -> None:
    n = store.create_account("first@example.org")
    accounts = SimpleNamespace(import_account=AsyncMock(side_effect=RuntimeError("sensitive details")))
    onboarding = LocalAutologinOnboarding(store, cast(AccountsService, accounts))

    with pytest.raises(RuntimeError, match="sensitive details"):
        await onboarding.import_auth(n, b"{}")

    marker = store.view_onboarding(n)
    assert marker["state"] == "failed"
    assert marker["error"] == "RuntimeError"
    assert "sensitive details" not in json.dumps(marker)


@pytest.mark.asyncio
async def test_onboarding_remove_deletes_only_the_linked_metis_account(store) -> None:
    first = store.create_account("first@example.org")
    second = store.create_account("second@example.org")
    store.mark_onboarding(first, "done", account_id="account-1")
    accounts = SimpleNamespace(delete_account=AsyncMock(return_value=True))
    onboarding = LocalAutologinOnboarding(store, cast(AccountsService, accounts))

    await onboarding.remove(first)

    accounts.delete_account.assert_awaited_once_with("account-1")
    assert store.get_account(first) is None
    assert store.get_account(second)["n"] == second


def test_import_batch_creates_isolated_records_without_leaking_input(store) -> None:
    importer = LocalAutologinImporter(store)
    result = importer.import_batch(
        f"first@example.org:{_PASSWORD}:{_SECRET}\nsecond@example.org:{_PASSWORD}:{_SECRET}",
        keep_profiles=True,
    )

    assert result["created"] == 2
    assert result["queued_login"] == 2
    assert result["queue"] == {"length": 2}
    assert [item["n"] for item in result["items"]] == [1, 2]
    assert store.credentials_complete(1)
    assert store.credentials_complete(2)
    assert store.view_onboarding(1)["state"] == "pending"
    assert (store.browser_dir(1) / ".keep-profile").exists()
    report = json.dumps(result, ensure_ascii=False)
    assert _PASSWORD not in report
    assert _SECRET not in report
    assert "example.org" not in report


def test_import_batch_updates_matching_credentials_and_rearms_queue(store) -> None:
    importer = LocalAutologinImporter(store)
    importer.import_batch(f"first@example.org:{_PASSWORD}:{_SECRET}")
    store.save_state(1, state="failed", halt=True, failures=3)

    unchanged = importer.import_batch(f"first@example.org:{_PASSWORD}:{_SECRET}")
    assert unchanged["created"] == 0
    assert unchanged["queued_login"] == 0
    assert unchanged["skipped"][0]["n"] == 1

    changed = importer.import_batch(f"FIRST@example.org:new-password:{_SECRET}")
    assert changed["created"] == 0
    assert changed["queued_login"] == 1
    assert changed["items"][0]["saved"] is True
    assert store.load_state(1)["halt"] is False
    assert store.load_state(1)["failures"] == 0
    assert store.queue_position(1) == (1, 1)
    assert store.load_credentials(1)["password"] == "new-password"


@pytest.mark.parametrize("state", ["parked", "failed"])
def test_unchanged_import_cannot_restart_an_email_challenge(store, state) -> None:
    importer = LocalAutologinImporter(store)
    batch = f"owner@example.org:{_PASSWORD}:{_SECRET}"
    importer.import_batch(batch)
    store.remove_from_queue(1)
    store.save_state(1, state=state, step="email_code", halt=False)
    with pytest.raises(LocalAutologinConflictError):
        store.claim_attempt(1, now=10_000)
    assert importer.import_batch(batch)["queued_login"] == 0
    assert store.queue_items() == []
    assert importer.import_batch(f"owner@example.org:corrected:{_SECRET}")["queued_login"] == 1
    assert store.load_state(1)["state"] == "idle"
    assert store.load_state(1)["step"] is None


def test_import_batch_links_completed_account_without_enqueueing(store) -> None:
    importer = LocalAutologinImporter(store)
    importer.import_batch(f"first@example.org:{_PASSWORD}:{_SECRET}")
    store.remove_from_queue(1)
    store.mark_onboarding(1, "done", account_id="account-1")

    result = importer.import_batch(f"first@example.org:{_PASSWORD}:{_SECRET}")

    assert result["linked_active"] == 1
    assert result["queued_login"] == 0
    assert store.queue_position(1) is None
    assert store.view_onboarding(1)["state"] == "done"


def test_import_batch_preserves_custom_separators_and_sanitizes_errors(store) -> None:
    importer = LocalAutologinImporter(store)
    result = importer.import_batch(
        f"first@example.org@@pa:ss@@{_SECRET}~~invalid",
        record_separator="~~",
        email_password_separator="@@",
        password_totp_separator="@@",
    )

    assert result["created"] == 1
    assert result["errors"][0]["line"] == 2
    assert store.load_credentials(1)["password"] == "pa:ss"
    assert _PASSWORD not in json.dumps(result)
    assert _SECRET not in json.dumps(result)


@pytest.mark.asyncio
async def test_internal_backend_uses_one_shared_supervisor(monkeypatch, store) -> None:
    monkeypatch.setenv("AUTOLOGIN_BACKEND", "internal")
    monkeypatch.setattr(LocalAutologinStore, "from_settings", classmethod(lambda cls: store))
    get_settings.cache_clear()
    try:
        client = AutologinClient.from_settings()
        second = AutologinClient.from_settings()

        assert isinstance(client, LocalAutologinClient)
        assert client._store is store
        assert isinstance(second, LocalAutologinClient)
        assert second._supervisor is client._supervisor
    finally:
        await close_local_autologin_supervisor()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_local_client_preserves_list_contract_and_rejects_missing_worker(store) -> None:
    client = LocalAutologinClient(store)
    imported = await client.request(
        "POST",
        "/accounts/import",
        payload={"text": f"first@example.org:{_PASSWORD}:{_SECRET}", "onboard_codex_lb": True},
    )

    assert imported["created"] == 1
    listed = await client.request("GET", "/accounts")
    account = listed["accounts"][0]
    assert account["state"] == "not_logged_in"
    assert account["auto"]["state"] == "idle"
    assert account["queue"] == {"pos": 1, "total": 1}
    assert _PASSWORD not in json.dumps(listed)
    assert _SECRET not in json.dumps(listed)

    with pytest.raises(AutologinUpstreamError) as error:
        await client.request("POST", "/accounts/1/autologin")
    assert error.value.status == 409


@pytest.mark.asyncio
async def test_local_delete_removes_only_the_linked_metis_account(store) -> None:
    first = store.create_account("first@example.org")
    second = store.create_account("second@example.org")
    store.mark_onboarding(first, "done", account_id="account-1")
    accounts = SimpleNamespace(delete_account=AsyncMock(return_value=True))
    client = LocalAutologinClient(store)

    result = await client.delete(first, cast(AccountsService, accounts))

    assert result == {"deleted": first}
    accounts.delete_account.assert_awaited_once_with("account-1")
    assert store.get_account(first) is None
    assert store.get_account(second) is not None


async def test_removing_grok_does_not_remove_a_codex_account_from_a_stale_marker(store) -> None:
    n = store.create_account("grok@example.org", provider="grok")
    store.mark_onboarding(n, "done", provider="grok", provider_account_key="subject", account_id="stale")
    accounts = SimpleNamespace(delete_account=AsyncMock())
    await LocalAutologinClient(store).delete(n, cast(AccountsService, accounts))
    accounts.delete_account.assert_not_awaited()
    assert store.get_account(n) is None


def test_sms_settings_links_and_attempt_are_durable_without_secret_files(store) -> None:
    text = (
        "https://phone.cdkfast.com/cdk/AAA11111\n"
        "https://phone.cdkfast.com/cdk/AAA11111\n"
        "https://phone.cdkfast.com/cdk/BBB22222"
    )
    assert store.add_sms_links(text) == {"added": 2, "found": 2}
    assert store.add_sms_links(text) == {"added": 0, "found": 2}
    assert store.sms_settings_view()["provider"] == "cdkfast"
    assert store.sms_settings_view()["links"]["free"] == 2

    view = store.update_sms_settings(
        provider="onlinesim",
        onlinesim_key="test-api-key",
        onlinesim_country="267",
        yescaptcha_key="test-captcha-key",
    )
    assert view["onlinesim_key_set"] is True
    assert view["yescaptcha_key_set"] is True
    assert "test-api-key" not in json.dumps(view)
    assert "test-captcha-key" not in json.dumps(view)
    assert "test-api-key" not in (store.root / "sms" / "settings.enc").read_bytes().decode()
    assert "test-captcha-key" not in (store.root / "sms" / "settings.enc").read_bytes().decode()

    n = store.create_account("first@example.org")
    store.save_sms_state({"attempt": {"n": n, "code": "AAA11111", "phone": "+26771234567"}})
    state_path = store.root / "sms" / "state.enc"
    assert b"+26771234567" not in state_path.read_bytes()
    assert store.sms_link_counts() == {"total": 2, "free": 1, "in_use": 1, "used": 0, "failed": 0}

    restored = LocalAutologinStore(store.root, store._encryptor)
    assert restored.load_sms_state()["attempt"]["phone"] == "+26771234567"
    assert restored.sms_settings_view()["onlinesim_key_set"] is True
    assert restored.sms_settings_view()["yescaptcha_key_set"] is True
    assert restored.yescaptcha_key() == "test-captcha-key"


def test_sms_commands_require_matching_attempt_and_survive_restart(store) -> None:
    first = store.create_account("first@example.org")
    second = store.create_account("second@example.org")
    with pytest.raises(LocalAutologinConflictError):
        store.request_sms_control(first, "next_link")

    store.save_sms_state({"attempt": {"n": first, "code": "AAA11111"}})
    assert store.request_sms_control(first, "refresh")["accepted"] is True
    assert store.request_sms_control(first, "next_link")["accepted"] is True
    assert store.request_sms_control(second, "retry")["accepted"] is True
    with pytest.raises(LocalAutologinConflictError):
        store.request_sms_control(second, "refresh")

    restored = LocalAutologinStore(store.root, store._encryptor)
    assert [command["action"] for command in restored.take_sms_commands()] == ["refresh", "next_link", "retry"]
    assert restored.take_sms_commands() == []

    store.request_sms_control(first, "next_link")
    store.request_sms_control(second, "retry")
    store.purge(first)
    assert store.load_sms_state()["attempt"] is None
    assert [(command["n"], command["action"]) for command in store.take_sms_commands()] == [(second, "retry")]


def _complete_credentials(store, n: int) -> None:
    store.save_credentials(n, email="first@example.org", password=_PASSWORD, totp_secret=_SECRET)


def test_browser_credentials_require_the_complete_import_shape(store) -> None:
    n = store.create_account("first@example.org")
    store.save_credentials(n, email="first@example.org")
    assert not store.credentials_complete(n)
    store.save_credentials(n, password=_PASSWORD)
    assert not store.credentials_complete(n)
    store.save_credentials(n, totp_secret=_SECRET)
    assert store.credentials_complete(n)


def test_attempt_ownership_survives_restart_and_rejects_stale_completion(store) -> None:
    first = store.create_account("first@example.org")
    second = store.create_account("second@example.org")
    _complete_credentials(store, first)
    _complete_credentials(store, second)
    store.enqueue(first, now=900)
    store.enqueue(second, now=901)

    claimed = store.claim_attempt(first, manual=True, now=1000)
    attempt_id = claimed["attempt_id"]
    assert store.current_attempt(1000) == {"n": first, "attempt_id": attempt_id}
    assert store.queue_position(first) is None
    assert store.queue_position(second) == (1, 1)
    with pytest.raises(LocalAutologinConflictError):
        store.claim_attempt(second, manual=True, now=1001)

    assert not store.heartbeat_attempt(first, "stale-attempt", now=1002)
    assert store.heartbeat_attempt(first, attempt_id, status="need_phone", step="phone", now=1003)
    assert not store.finish_attempt(first, "stale-attempt", status="done", now=1004)
    assert store.load_state(first)["state"] == "need_phone"
    assert store.finish_attempt(first, attempt_id, status="done", now=1005)
    assert store.current_attempt(1005) is None

    replacement = store.claim_attempt(second, manual=True, now=1006)["attempt_id"]
    restored = LocalAutologinStore(store.root, store._encryptor)
    assert restored.current_attempt(1006) == {"n": second, "attempt_id": replacement}
    assert not restored.finish_attempt(second, attempt_id, status="done", now=1007)
    assert restored.load_state(second)["state"] == "running"
    assert restored.finish_attempt(second, replacement, status="failed", step="cancelled", now=1008)
    assert restored.load_state(second)["failures"] == 0


def test_poll_heartbeat_preserves_the_owner_visible_step(store) -> None:
    n = store.create_account("first@example.org")
    _complete_credentials(store, n)
    attempt = store.claim_attempt(n, manual=True, now=1_000)["attempt_id"]
    assert store.heartbeat_attempt(n, attempt, status="need_help", step="captcha", now=1_001)
    assert store.heartbeat_attempt(n, attempt, step="login_poll", now=1_002)
    state = store.load_state(n)
    assert state["state"] == "need_help"
    assert state["step"] == "captcha"
    assert store.heartbeat_attempt(n, attempt, status="running", step="resumed", now=1_003)
    assert store.load_state(n)["step"] == "resumed"
    assert store.finish_attempt(n, attempt, status="failed", step="cancelled", now=1_004)


def test_automatic_attempt_gates_and_manual_retry(store) -> None:
    n = store.create_account("first@example.org")
    _complete_credentials(store, n)
    attempt = store.claim_attempt(n, now=10_000)["attempt_id"]
    assert store.finish_attempt(n, attempt, status="failed", error="safe failure", now=10_010)
    assert store.load_state(n)["failures"] == 1

    with pytest.raises(LocalAutologinConflictError):
        store.claim_attempt(n, now=10_011)
    replacement = store.claim_attempt(n, manual=True, now=10_012)["attempt_id"]
    assert store.load_state(n)["failures"] == 0
    assert store.finish_attempt(n, replacement, status="failed", now=10_013)
    store.save_state(n, halt=True)
    with pytest.raises(LocalAutologinConflictError):
        store.claim_attempt(n, now=50_000)
    assert store.claim_attempt(n, manual=True, now=50_001)["attempt_id"]


def test_email_wait_stays_parked_until_explicit_resume(store) -> None:
    n = store.create_account("owner@example.org")
    _complete_credentials(store, n)
    attempt = store.claim_attempt(n, now=10_000)["attempt_id"]
    assert store.heartbeat_attempt(n, attempt, status="waiting_owner", step="email_code", now=10_010)
    assert store.finish_attempt(n, attempt, status="parked", now=10_020)
    state = store.load_state(n)
    assert (state["step"], state.get("halt"), state.get("failures", 0)) == ("email_code", True, 0)
    store.save_state(n, halt=False)
    store.enqueue(n, now=12_000)
    with pytest.raises(LocalAutologinConflictError):
        store.claim_attempt(n, now=14_000)
    assert store.queue_position(n) == (1, 1)
    replacement = store.claim_attempt(n, manual=True, now=14_001)
    assert replacement["attempt_id"] != attempt
    assert store.queue_position(n) is None
    assert store.finish_attempt(n, replacement["attempt_id"], status="done", now=14_002)
    assert store.load_state(n)["step"] is None


def test_browser_failure_after_leaving_email_challenge_keeps_ordinary_failure_policy(store) -> None:
    n = store.create_account("owner@example.org")
    _complete_credentials(store, n)
    attempt = store.claim_attempt(n, now=10_000)["attempt_id"]
    assert store.heartbeat_attempt(n, attempt, status="need_help", step="email_code", now=10_010)
    assert store.heartbeat_attempt(n, attempt, status="running", step="resumed", now=10_011)
    assert store.finish_attempt(n, attempt, status="failed", step="browser_dead", now=10_012)
    state = store.load_state(n)
    assert (state["state"], state["step"], state["failures"]) == ("failed", "browser_dead", 1)
    assert not state.get("halt")


def test_automatic_retries_open_at_thirty_minutes_and_stop_after_three_failures(store) -> None:
    n = store.create_account("retry@example.org")
    _complete_credentials(store, n)
    for index in range(3):
        now = 10_000 + 1800 * index
        if index:
            with pytest.raises(LocalAutologinConflictError):
                store.claim_attempt(n, now=now - 0.01)
        claim = store.claim_attempt(n, now=now)
        assert store.finish_attempt(n, claim["attempt_id"], status="failed", now=now + 1)
        assert store.load_state(n)["failures"] == index + 1
    with pytest.raises(LocalAutologinConflictError):
        store.claim_attempt(n, now=10_000 + 1800 * 3)
    assert store.current_attempt() is None


def test_incomplete_credentials_do_not_claim_or_delete_existing_attempts(store) -> None:
    n = store.create_account("first@example.org")
    store.save_credentials(n, email="first@example.org")
    with pytest.raises(ValueError, match="почту, пароль и секрет TOTP"):
        store.claim_attempt(n, manual=True)
    assert store.current_attempt() is None
    assert store.load_state(n) == {}


def test_concurrent_claims_have_exactly_one_global_owner(store) -> None:
    accounts = [store.create_account(f"account-{index}@example.org") for index in range(2)]
    for n in accounts:
        _complete_credentials(store, n)

    def claim(n: int):
        try:
            return store.claim_attempt(n, manual=True, now=10_000)
        except LocalAutologinConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, accounts))

    claimed = [result for result in results if result is not None]
    assert len(claimed) == 1
    assert store.current_attempt(10_000) == {
        "n": claimed[0]["n"],
        "attempt_id": claimed[0]["attempt_id"],
    }


@pytest.mark.asyncio
async def test_onboarding_rejects_a_different_oauth_identity_before_import(store) -> None:
    n = store.create_account("first@example.org")
    payload = base64.urlsafe_b64encode(json.dumps({"email": "other@example.org"}).encode()).decode().rstrip("=")
    raw = json.dumps(
        {
            "tokens": {
                "idToken": f"header.{payload}.signature",
                "accessToken": "access-test",
                "refreshToken": "refresh-test",
            }
        }
    ).encode()
    accounts = SimpleNamespace(import_account=AsyncMock())
    onboarding = LocalAutologinOnboarding(store, cast(AccountsService, accounts))

    with pytest.raises(ValueError, match="does not match"):
        await onboarding.import_auth(n, raw)

    accounts.import_account.assert_not_awaited()
    marker = store.view_onboarding(n)
    assert marker["state"] == "failed"
    assert marker["error"] == "ValueError"
    assert "access-test" not in json.dumps(marker)
