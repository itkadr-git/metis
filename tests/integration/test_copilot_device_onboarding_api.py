from __future__ import annotations

import asyncio
import json
from time import time

import pytest
from sqlalchemy import select

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dashboard_access import PRESET_ROLE_IDS, PresetRoleSlug
from app.core.crypto import TokenEncryptor
from app.db.models import AuditLog, DashboardSettings, DashboardUser, ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.descriptors import ProviderKey
from app.modules.account_providers.repository import ProviderAccountRepository
from app.modules.dashboard_auth.service import DASHBOARD_SESSION_COOKIE, get_dashboard_session_store

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_BASE = "/api/provider-accounts/copilot/auth"
_GITHUB_ID = 123456


async def _user(user_id: str) -> None:
    async with SessionLocal() as db, db.begin():
        db.add(DashboardUser(id=user_id, username=user_id, role_id=PRESET_ROLE_IDS[PresetRoleSlug.ADMIN]))


def _session(user_id: str) -> str:
    return get_dashboard_session_store().create_user_session(
        user_id,
        0,
        password_verified=True,
        totp_verified=True,
        ttl_seconds=900,
        step_up_verified_at=int(time()),
    )


@pytest.fixture
async def github(async_client, monkeypatch):
    from app.core.clients import copilot_oauth
    from app.modules.account_providers import copilot_auth

    await _user("user-a")
    await _user("user-b")
    async with SessionLocal() as db, db.begin():
        settings = await db.get(DashboardSettings, 1)
        assert settings is not None
        settings.copilot_oauth_client_id = "client-id"
        settings.copilot_required_organization = "required-org"
    calls = {"start": 0, "token": 0, "user": 0, "orgs": 0}

    async def start(*args, **kwargs):
        calls["start"] += 1
        return copilot_oauth.CopilotDeviceCode(
            device_code="secret-device-code",
            user_code="USER-CODE",
            verification_url="https://github.com/login/device",
            interval_seconds=5,
            expires_in_seconds=600,
        )

    async def token(*args, **kwargs):
        calls["token"] += 1
        await asyncio.sleep(0.01)
        return copilot_oauth.CopilotToken(access_token="secret-github-token", expires_at=None)

    async def user(*args, **kwargs):
        calls["user"] += 1
        return copilot_oauth.CopilotUser(
            id=_GITHUB_ID, login="octocat", display_name="Octo Cat", email="octo@example.org"
        )

    async def orgs(*args, **kwargs):
        calls["orgs"] += 1
        return {"required-org"}

    monkeypatch.setattr(copilot_auth, "request_copilot_device_code", start)
    monkeypatch.setattr(copilot_auth, "poll_copilot_device_token", token)
    monkeypatch.setattr(copilot_auth, "fetch_copilot_user", user)
    monkeypatch.setattr(copilot_auth, "list_copilot_organizations", orgs)
    async_client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-a"))
    return async_client, calls


async def _start(client):
    response = await client.post(_BASE + "/start")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["userCode"] == "USER-CODE" and body["verificationUrl"] == "https://github.com/login/device"
    assert "secret-device-code" not in response.text
    return body["flowId"]


async def _poll(client, flow_id):
    return await client.post(_BASE + "/poll", json={"flowId": flow_id})


async def test_user_bound_onboarding_is_single_flight_and_prevents_takeover(github):
    client, calls = github
    flow_id = await _start(client)
    first, second = await asyncio.gather(_poll(client, flow_id), _poll(client, flow_id))
    assert first.status_code == second.status_code == 200
    for response in (first, second):
        assert response.json()["status"] == "success"
        assert response.json()["created"] is True
        assert response.json()["accountKey"].startswith("copilot-user-")
        assert "secret-github-token" not in response.text and "secret-device-code" not in response.text
    assert calls == {"start": 1, "token": 1, "user": 1, "orgs": 1}
    account_key = first.json()["accountKey"]

    status = await client.get(_BASE + "/status", params={"flowId": flow_id})
    assert status.status_code == 200 and status.json()["status"] == "success"
    assert calls["token"] == 1
    async with SessionLocal() as db:
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, account_key))
        assert account is not None
        assert account.owner_user_id == "user-a"
        assert account.identity_subject == str(_GITHUB_ID)
        assert account.provider_project_id == "required-org"
        assert account.refresh_token_encrypted is None
        repository = ProviderAccountRepository(db, TokenEncryptor())
        assert repository.decrypt_credentials(account).access_token == "secret-github-token"
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as db:
        rows = (await db.scalars(select(AuditLog).where(AuditLog.action == "copilot_provider_account_onboarded"))).all()
        assert len(rows) == 1
        assert str(_GITHUB_ID) not in str(rows[0].details)
        assert "required-org" not in str(rows[0].details)
        assert "secret-github-token" not in str(rows[0].details)

    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-b"))
    assert (await _poll(client, flow_id)).status_code == 404
    other_flow = await _start(client)
    conflict = await _poll(client, other_flow)
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "copilot_account_owned"
    async with SessionLocal() as db:
        account = await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, account_key))
        assert account is not None and account.owner_user_id == "user-a"

    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-a"))
    repeated_flow = await _start(client)
    repeated = await _poll(client, repeated_flow)
    assert repeated.status_code == 200 and repeated.json()["created"] is False
    assert repeated.json()["previousState"] == "active"


async def test_cancel_is_owner_scoped_and_transport_retry_stays_pending(github, monkeypatch):
    from app.core.clients import copilot_oauth

    client, calls = github
    flow_id = await _start(client)
    attempts = 0

    async def unavailable(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        raise copilot_oauth.CopilotOAuthError("transport_error", "Could not reach GitHub; check network/proxy egress")

    monkeypatch.setattr("app.modules.account_providers.copilot_auth.poll_copilot_device_token", unavailable)
    pending = await _poll(client, flow_id)
    assert pending.status_code == 200 and pending.json()["status"] == "pending"
    assert pending.json()["errorMessage"] == "Could not reach GitHub; check network/proxy egress"
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-b"))
    assert (await client.post(_BASE + "/cancel", json={"flowId": flow_id})).status_code == 404
    client.cookies.set(DASHBOARD_SESSION_COOKIE, _session("user-a"))
    cancelled = await client.post(_BASE + "/cancel", json={"flowId": flow_id})
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "denied"
    assert (await _poll(client, flow_id)).json()["status"] == "denied"
    assert attempts == 1
    async with SessionLocal() as db:
        assert await db.get(ProviderAccount, (ProviderKey.GITHUB_COPILOT.value, "copilot-user-missing")) is None
        assert (
            await db.scalars(select(AuditLog).where(AuditLog.action == "copilot_provider_account_onboarded"))
        ).all() == []


async def test_missing_configuration_and_client_identity_are_refused_before_provider_io(github):
    client, calls = github
    response = await client.post(
        _BASE + "/start",
        json={"accountKey": "attacker", "ownerUserId": "user-b", "organization": "other"},
    )
    assert response.status_code == 422 and calls["start"] == 0
    async with SessionLocal() as db, db.begin():
        settings = await db.get(DashboardSettings, 1)
        assert settings is not None
        settings.copilot_oauth_client_id = None
    missing = await client.post(_BASE + "/start")
    assert missing.status_code == 503 and missing.json()["error"]["code"] == "copilot_not_configured"
    assert calls["start"] == 0


async def test_slow_down_transport_recovery_and_expiry(github, monkeypatch):
    from app.core.clients import copilot_oauth

    client, calls = github
    attempts = 0

    async def sequence(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        calls["token"] += 1
        if attempts == 1:
            return copilot_oauth.CopilotDevicePending(slow_down=True)
        if attempts == 2:
            raise copilot_oauth.CopilotOAuthError(
                "transport_error", "Could not reach GitHub; check network/proxy egress"
            )
        return copilot_oauth.CopilotToken(access_token="secret-github-token", expires_at=None)

    monkeypatch.setattr("app.modules.account_providers.copilot_auth.poll_copilot_device_token", sequence)
    flow_id = await _start(client)
    slowed = await _poll(client, flow_id)
    assert slowed.json()["status"] == "pending" and slowed.json()["intervalSeconds"] == 10
    retry = await _poll(client, flow_id)
    assert retry.json()["status"] == "pending" and retry.json()["errorMessage"].startswith("Could not reach GitHub")
    recovered = await _poll(client, flow_id)
    assert recovered.status_code == 200 and recovered.json()["status"] == "success"
    assert calls["token"] == 3

    async def expired(*args, **kwargs):
        raise copilot_oauth.CopilotOAuthError("expired_token", "GitHub device code expired")

    monkeypatch.setattr("app.modules.account_providers.copilot_auth.poll_copilot_device_token", expired)
    expired_flow = await _start(client)
    terminal = await _poll(client, expired_flow)
    assert terminal.status_code == 200 and terminal.json()["status"] == "expired"
    assert (await _poll(client, expired_flow)).json()["status"] == "expired"


async def test_configuration_update_invalidates_pending_flow_and_audits_without_values(github):
    client, calls = github
    flow_id = await _start(client)
    current = await client.get(_BASE + "/config")
    assert current.status_code == 200
    assert current.json() == {
        "configured": True,
        "clientId": "client-id",
        "requiredOrganization": "required-org",
    }

    updated = await client.put(
        _BASE + "/config",
        json={"clientId": "new-client-id", "requiredOrganization": "new-org"},
    )
    assert updated.status_code == 200 and updated.json()["configured"] is True
    assert updated.json()["clientId"] == "new-client-id"
    assert updated.json()["requiredOrganization"] == "new-org"
    assert (await _poll(client, flow_id)).status_code == 404
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as db:
        (record,) = (await db.scalars(select(AuditLog).where(AuditLog.action == "copilot_oauth_configured"))).all()
        assert record.details is not None
        assert json.loads(record.details) == {"configured": True}
        assert "new-client-id" not in str(record.details) and "new-org" not in str(record.details)
