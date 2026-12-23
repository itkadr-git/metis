from __future__ import annotations

import base64
import json
from datetime import datetime

import pytest
from cryptography.fernet import Fernet

from app.core.clients.oauth import DeviceCode, OAuthTokens
from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import Account, AccountStatus
from app.db.session import get_background_session
from app.dependencies import get_accounts_context
from app.modules.accounts.repository import AccountsRepository
from app.modules.autologin.local.device_flow import auth_file_bytes
from app.modules.autologin.local.onboarding import LocalAutologinOnboarding
from app.modules.autologin.local.store import LocalAutologinStore
from app.modules.autologin.local.worker import AttemptWorker, onboard_local_auth

pytestmark = pytest.mark.integration


@pytest.mark.asyncio
async def test_worker_onboards_real_auth_into_the_current_accounts_db(async_client, tmp_path) -> None:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account("first@example.org")
    store.save_credentials(
        n,
        email="first@example.org",
        password="test-password-not-a-real-credential",
        totp_secret="JBSWY3DPEHPK3PXP",
    )
    store.request_onboarding(n)
    attempt_id = store.claim_attempt(n, manual=True)["attempt_id"]
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "email": "first@example.org",
                    "https://api.openai.com/auth": {"chatgpt_account_id": "workspace-worker-test"},
                }
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    raw = auth_file_bytes(
        OAuthTokens(
            access_token="worker-access-test",
            refresh_token="worker-refresh-test",
            id_token=f"header.{payload}.signature",
        )
    )

    class OAuth:
        async def start(self, *args, **kwargs):
            return DeviceCode("https://auth.openai.com/codex/device", "PUBLIC-CODE", "device-id", 1, 60)

        async def poll(self, *args, **kwargs):
            return raw

    class Driver:
        async def run(self):
            pass

    worker = AttemptWorker(
        store,
        n,
        attempt_id,
        OAuth(),
        lambda code: Driver(),
        lambda value: onboard_local_auth(store, n, value),
    )
    await worker.run()

    marker = store.view_onboarding(n)
    assert marker is not None and marker["state"] == "done"
    assert store.load_state(n)["state"] == "done"
    async with get_background_session() as session:
        account = await AccountsRepository(session).get_by_id(marker["account_id"])
        assert account is not None
        assert account.email == "first@example.org"
        assert account.chatgpt_account_id == "workspace-worker-test"
        assert b"worker-access-test" not in account.access_token_encrypted
        assert b"worker-refresh-test" not in account.refresh_token_encrypted

    async with get_background_session() as session:
        accounts = get_accounts_context(session).service
        await LocalAutologinOnboarding(store, accounts).remove(n)
    assert store.get_account(n) is None


@pytest.mark.asyncio
async def test_onboarding_consolidates_exact_identity_duplicate(async_client, tmp_path) -> None:
    store = LocalAutologinStore(tmp_path / "autologin", TokenEncryptor(key=Fernet.generate_key()))
    n = store.create_account("first@example.org")
    store.mark_onboarding(n, "done", account_id="canonical-account")
    encryptor = TokenEncryptor()
    async with get_background_session() as session:
        session.add_all(
            [
                Account(
                    id="canonical-account",
                    chatgpt_account_id="upstream-duplicate",
                    email="first@example.org",
                    plan_type="plus",
                    access_token_encrypted=encryptor.encrypt("old-access"),
                    refresh_token_encrypted=encryptor.encrypt("old-refresh"),
                    id_token_encrypted=encryptor.encrypt("old-id"),
                    last_refresh=utcnow(),
                    created_at=datetime(2026, 1, 1),
                    status=AccountStatus.ACTIVE,
                ),
                Account(
                    id="reauth-duplicate",
                    chatgpt_account_id="upstream-duplicate",
                    email="first@example.org",
                    plan_type="plus",
                    access_token_encrypted=encryptor.encrypt("stale-access"),
                    refresh_token_encrypted=encryptor.encrypt("stale-refresh"),
                    id_token_encrypted=encryptor.encrypt("stale-id"),
                    last_refresh=utcnow(),
                    created_at=datetime(2026, 1, 2),
                    status=AccountStatus.REAUTH_REQUIRED,
                ),
            ]
        )
        await session.commit()

    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "email": "first@example.org",
                    "https://api.openai.com/auth": {"chatgpt_account_id": "upstream-duplicate"},
                }
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    raw = auth_file_bytes(
        OAuthTokens(
            access_token="fresh-access-test",
            refresh_token="fresh-refresh-test",
            id_token=f"header.{payload}.signature",
        )
    )

    marker = await onboard_local_auth(store, n, raw)

    assert marker["account_id"] == "canonical-account"
    assert marker["state"] == "done"
    async with get_background_session() as session:
        accounts = await AccountsRepository(session).list_accounts()
        assert [account.id for account in accounts] == ["canonical-account"]
        assert accounts[0].status is AccountStatus.ACTIVE
        assert accounts[0].chatgpt_account_id == "upstream-duplicate"
