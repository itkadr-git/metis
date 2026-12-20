"""Route-level coverage for the `/api/provider-accounts` dashboard surface.

Every test drives the real FastAPI routes over the shared test application:
onboard, list and delete go through HTTP, store assertions read the real
database, and the leakage assertions cover response bodies, captured
application logs, stored ciphertext columns, and audit rows.
"""

from __future__ import annotations

import json
import logging

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
)
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardPermissionError
from app.db.models import AuditLog, ProviderAccount
from app.db.session import SessionLocal

pytestmark = pytest.mark.integration

GEMINI_ACCOUNT_KEY = "acct-google-1"
ANTIGRAVITY_ACCOUNT_KEY = "acct-google-2"
SUBJECT = "sub-google-1"
ACCESS_TOKEN = "provider-access-secret"
REFRESH_TOKEN = "provider-refresh-secret"
ID_TOKEN = "provider-id-secret"
ROTATED_ACCESS_TOKEN = "provider-access-rotated"
ROTATED_REFRESH_TOKEN = "provider-refresh-rotated"
PLAINTEXT_TOKENS = (ACCESS_TOKEN, REFRESH_TOKEN, ID_TOKEN, ROTATED_ACCESS_TOKEN, ROTATED_REFRESH_TOKEN)
MUTATION_ACTIONS = ("provider_account_onboarded", "provider_account_deleted")
ONBOARD_URL = "/api/provider-accounts/onboard"
LIST_URL = "/api/provider-accounts"


def _onboard_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "provider": "gemini",
        "accountKey": GEMINI_ACCOUNT_KEY,
        "identitySubject": SUBJECT,
        "email": "user@gmail.com",
        "displayName": "Primary Google account",
        "accessToken": ACCESS_TOKEN,
        "refreshToken": REFRESH_TOKEN,
        "idToken": ID_TOKEN,
    }
    payload.update(overrides)
    return {key: value for key, value in payload.items() if value is not None}


def _deny_admin():
    async def _raise() -> None:
        raise DashboardPermissionError("denied", code="permission_denied")

    return _raise


def _deny_write():
    async def _raise() -> None:
        raise DashboardPermissionError(
            "Read-only dashboard access cannot modify dashboard state",
            code="read_only_access",
        )

    return _raise


async def _stored_rows() -> list[ProviderAccount]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount).order_by(ProviderAccount.provider_key))
        return list(result.scalars().all())


def _details(row: AuditLog) -> dict[str, object]:
    assert row.details is not None
    return json.loads(row.details)


async def _audit_rows(actions: tuple[str, ...]) -> list[AuditLog]:
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        result = await session.execute(select(AuditLog).where(AuditLog.action.in_(actions)).order_by(AuditLog.id))
        return list(result.scalars().all())


@pytest.mark.asyncio
async def test_onboard_create_list_and_provider_filter(async_client: AsyncClient):
    listed = await async_client.get(LIST_URL)
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"accounts": []}

    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["created"] is True
    assert body["previousState"] is None
    account = body["account"]
    assert account["provider"] == "gemini"
    assert account["accountKey"] == GEMINI_ACCOUNT_KEY
    assert account["state"] == "active"
    assert account["email"] == "user@gmail.com"
    assert account["displayName"] == "Primary Google account"
    assert account["identitySubject"] == SUBJECT
    for field in ("lastRefresh", "createdAt", "updatedAt"):
        assert account[field] is not None and account[field].endswith("Z")
    assert "tokens" not in account
    for token in PLAINTEXT_TOKENS:
        assert token not in created.text

    # The same opaque account key under a second provider stays an
    # independent record, and the shared identity subject is per provider.
    second = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(provider="antigravity", identitySubject=SUBJECT, idToken=None),
    )
    assert second.status_code == 200, second.text
    assert second.json()["account"]["provider"] == "antigravity"

    listed = await async_client.get(LIST_URL)
    accounts = listed.json()["accounts"]
    assert [(row["provider"], row["accountKey"]) for row in accounts] == [
        ("antigravity", GEMINI_ACCOUNT_KEY),
        ("gemini", GEMINI_ACCOUNT_KEY),
    ]

    gemini_only = await async_client.get(LIST_URL, params={"provider": "gemini"})
    assert gemini_only.status_code == 200, gemini_only.text
    assert [(row["provider"], row["accountKey"]) for row in gemini_only.json()["accounts"]] == [
        ("gemini", GEMINI_ACCOUNT_KEY)
    ]

    antigravity_only = await async_client.get(LIST_URL, params={"provider": "antigravity"})
    assert antigravity_only.status_code == 200, antigravity_only.text
    assert len(antigravity_only.json()["accounts"]) == 1
    assert antigravity_only.json()["accounts"][0]["state"] == "active"


@pytest.mark.asyncio
async def test_onboard_reimport_updates_one_record_in_place(async_client: AsyncClient):
    first = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert first.status_code == 200, first.text

    reimported = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(
            displayName="Renamed account",
            accessToken=ROTATED_ACCESS_TOKEN,
            refreshToken=ROTATED_REFRESH_TOKEN,
            idToken=None,
        ),
    )
    assert reimported.status_code == 200, reimported.text
    body = reimported.json()
    assert body["created"] is False
    assert body["previousState"] == "active"
    assert body["account"]["displayName"] == "Renamed account"
    assert body["account"]["state"] == "active"
    for token in PLAINTEXT_TOKENS:
        assert token not in reimported.text

    listed = await async_client.get(LIST_URL)
    assert len(listed.json()["accounts"]) == 1

    rows = await _stored_rows()
    assert len(rows) == 1
    row = rows[0]
    encryptor = TokenEncryptor()
    assert encryptor.decrypt(row.access_token_encrypted) == ROTATED_ACCESS_TOKEN
    assert encryptor.decrypt(row.refresh_token_encrypted) == ROTATED_REFRESH_TOKEN
    assert row.id_token_encrypted is None
    assert ROTATED_ACCESS_TOKEN.encode() not in row.access_token_encrypted


@pytest.mark.asyncio
async def test_reimport_keeps_a_paused_record_paused(async_client: AsyncClient):
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text
    async with SessionLocal() as session:
        row = (await session.execute(select(ProviderAccount))).scalar_one()
        row.state = "paused"
        await session.commit()

    reimported = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(
            accessToken=ROTATED_ACCESS_TOKEN,
            refreshToken=ROTATED_REFRESH_TOKEN,
            idToken=None,
        ),
    )
    assert reimported.status_code == 200, reimported.text
    body = reimported.json()
    assert body["created"] is False
    assert body["previousState"] == "paused"
    assert body["account"]["state"] == "paused"


@pytest.mark.asyncio
async def test_reimport_of_a_banned_record_conflicts_without_writing(async_client: AsyncClient):
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text
    async with SessionLocal() as session:
        row = (await session.execute(select(ProviderAccount))).scalar_one()
        row.state = "banned"
        await session.commit()

    refused = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(
            accessToken=ROTATED_ACCESS_TOKEN,
            refreshToken=ROTATED_REFRESH_TOKEN,
            idToken=None,
        ),
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "provider_state_transition_invalid"

    rows = await _stored_rows()
    assert len(rows) == 1
    encryptor = TokenEncryptor()
    assert rows[0].state == "banned"
    assert encryptor.decrypt(rows[0].access_token_encrypted) == ACCESS_TOKEN

    listed = await async_client.get(LIST_URL)
    assert listed.json()["accounts"][0]["state"] == "banned"


@pytest.mark.asyncio
async def test_delete_is_explicit_idempotent_and_provider_scoped(async_client: AsyncClient):
    for provider in ("gemini", "antigravity"):
        response = await async_client.post(
            ONBOARD_URL,
            json=_onboard_payload(provider=provider, identitySubject=None, idToken=None),
        )
        assert response.status_code == 200, response.text

    deleted = await async_client.delete(f"/api/provider-accounts/gemini/{GEMINI_ACCOUNT_KEY}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {
        "provider": "gemini",
        "accountKey": GEMINI_ACCOUNT_KEY,
        "status": "deleted",
        "removed": True,
    }

    listed = await async_client.get(LIST_URL)
    assert [(row["provider"], row["state"]) for row in listed.json()["accounts"]] == [("antigravity", "active")]

    repeated = await async_client.delete(f"/api/provider-accounts/gemini/{GEMINI_ACCOUNT_KEY}")
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["status"] == "absent"
    assert repeated.json()["removed"] is False

    listed = await async_client.get(LIST_URL)
    assert [row["provider"] for row in listed.json()["accounts"]] == ["antigravity"]


@pytest.mark.asyncio
async def test_unknown_provider_is_rejected_without_writing(async_client: AsyncClient):
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload(provider="nonexistent"))
    assert created.status_code == 404, created.text
    assert created.json()["error"]["code"] == "unknown_provider"

    filtered = await async_client.get(LIST_URL, params={"provider": "nonexistent"})
    assert filtered.status_code == 404, filtered.text
    assert filtered.json()["error"]["code"] == "unknown_provider"

    deleted = await async_client.delete("/api/provider-accounts/nonexistent/key")
    assert deleted.status_code == 404, deleted.text
    assert deleted.json()["error"]["code"] == "unknown_provider"

    listed = await async_client.get(LIST_URL)
    assert listed.json() == {"accounts": []}


@pytest.mark.asyncio
async def test_duplicate_identity_subject_conflicts_per_provider(async_client: AsyncClient):
    first = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert first.status_code == 200, first.text

    conflict = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(accountKey=ANTIGRAVITY_ACCOUNT_KEY),
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "duplicate_provider_identity"
    assert ANTIGRAVITY_ACCOUNT_KEY in conflict.json()["error"]["message"]
    for token in PLAINTEXT_TOKENS:
        assert token not in conflict.text

    listed = await async_client.get(LIST_URL)
    assert [row["accountKey"] for row in listed.json()["accounts"]] == [GEMINI_ACCOUNT_KEY]

    own_key = await async_client.post(ONBOARD_URL, json=_onboard_payload(idToken=None))
    assert own_key.status_code == 200, own_key.text
    assert own_key.json()["created"] is False

    subjectless = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(accountKey=ANTIGRAVITY_ACCOUNT_KEY, identitySubject=None, idToken=None),
    )
    assert subjectless.status_code == 200, subjectless.text
    assert subjectless.json()["created"] is True


@pytest.mark.asyncio
async def test_blank_credential_and_identity_are_rejected_safely(async_client: AsyncClient):
    blank_token = await async_client.post(ONBOARD_URL, json=_onboard_payload(accessToken="   "))
    assert blank_token.status_code == 400, blank_token.text
    assert blank_token.json()["error"]["code"] == "incomplete_provider_account_credentials"
    assert "access token" in blank_token.json()["error"]["message"]
    assert "   " not in blank_token.text

    blank_key = await async_client.post(ONBOARD_URL, json=_onboard_payload(accountKey="   "))
    assert blank_key.status_code == 422, blank_key.text
    assert blank_key.json()["error"]["code"] == "validation_error"

    missing_token = await async_client.post(ONBOARD_URL, json=_onboard_payload(accessToken=None))
    assert missing_token.status_code == 422, missing_token.text

    listed = await async_client.get(LIST_URL)
    assert listed.json() == {"accounts": []}


@pytest.mark.asyncio
async def test_reads_and_mutations_require_admin_access(async_client: AsyncClient, app_instance: FastAPI):
    app_instance.dependency_overrides[require_dashboard_admin_access] = _deny_admin()
    try:
        listed = await async_client.get(LIST_URL)
        onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)
    assert listed.status_code == 403, listed.text
    assert listed.json()["error"]["code"] == "permission_denied"
    assert onboarded.status_code == 403, onboarded.text
    assert await _audit_rows(MUTATION_ACTIONS) == []


@pytest.mark.asyncio
async def test_mutations_require_write_access(async_client: AsyncClient, app_instance: FastAPI):
    app_instance.dependency_overrides[require_dashboard_write_access] = _deny_write()
    try:
        onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
        deleted = await async_client.delete(f"/api/provider-accounts/gemini/{GEMINI_ACCOUNT_KEY}")
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_write_access, None)
    assert onboarded.status_code == 403, onboarded.text
    assert onboarded.json()["error"]["code"] == "read_only_access"
    assert deleted.status_code == 403, deleted.text

    listed = await async_client.get(LIST_URL)
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"accounts": []}
    assert await _audit_rows(MUTATION_ACTIONS) == []


@pytest.mark.asyncio
async def test_mutations_write_audit_events_without_credentials(async_client: AsyncClient):
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text
    first_delete = await async_client.delete(f"/api/provider-accounts/gemini/{GEMINI_ACCOUNT_KEY}")
    assert first_delete.status_code == 200, first_delete.text
    second_delete = await async_client.delete(f"/api/provider-accounts/gemini/{GEMINI_ACCOUNT_KEY}")
    assert second_delete.status_code == 200, second_delete.text

    rows = await _audit_rows(MUTATION_ACTIONS)
    assert [row.action for row in rows] == [
        "provider_account_onboarded",
        "provider_account_deleted",
        "provider_account_deleted",
    ]
    onboarded_row = rows[0]
    assert onboarded_row.target_type == "provider_account"
    assert onboarded_row.target_id == f"gemini:{GEMINI_ACCOUNT_KEY}"
    assert _details(onboarded_row) == {
        "provider": "gemini",
        "account_key": GEMINI_ACCOUNT_KEY,
        "created": True,
        "previous_state": None,
    }
    assert [_details(row)["removed"] for row in rows[1:]] == [True, False]
    for row in rows:
        rendered = f"{row.target_id} {row.details}"
        for token in PLAINTEXT_TOKENS:
            assert token not in rendered


@pytest.mark.asyncio
async def test_no_token_or_ciphertext_leakage_in_responses_and_logs(async_client: AsyncClient, caplog):
    caplog.set_level(logging.DEBUG)
    bodies: list[str] = []

    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text
    conflict = await async_client.post(ONBOARD_URL, json=_onboard_payload(accountKey=ANTIGRAVITY_ACCOUNT_KEY))
    assert conflict.status_code == 409, conflict.text
    unknown = await async_client.post(ONBOARD_URL, json=_onboard_payload(provider="nonexistent"))
    assert unknown.status_code == 404, unknown.text
    listed = await async_client.get(LIST_URL)
    assert listed.status_code == 200, listed.text

    rows = await _stored_rows()
    assert rows, "expected a stored provider account row to inspect ciphertext"
    ciphertext_strings: list[str] = []
    for row in rows:
        for column in (row.access_token_encrypted, row.refresh_token_encrypted, row.id_token_encrypted):
            if column is None:
                continue
            for token in PLAINTEXT_TOKENS:
                assert token.encode() not in column
            ciphertext_strings.append(column.decode("ascii"))

    deleted = await async_client.delete(f"/api/provider-accounts/gemini/{GEMINI_ACCOUNT_KEY}")
    assert deleted.status_code == 200, deleted.text
    bodies.extend([created.text, conflict.text, unknown.text, listed.text, deleted.text])

    audit_rows = await _audit_rows(MUTATION_ACTIONS)
    assert audit_rows

    rendered_bodies = "\n".join(bodies)
    rendered_logs = caplog.text
    for token in PLAINTEXT_TOKENS:
        assert token not in rendered_bodies
        assert token not in rendered_logs
    for ciphertext in ciphertext_strings:
        assert ciphertext not in rendered_bodies
        assert ciphertext not in rendered_logs
    for row in audit_rows:
        rendered_audit = f"{row.target_id} {row.details}"
        for token in PLAINTEXT_TOKENS:
            assert token not in rendered_audit
