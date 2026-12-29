"""Route-level coverage for the `/api/provider-accounts` dashboard surface.

Every test drives the real FastAPI routes over the shared test application:
onboard, list, delete and the lifecycle state transition go through HTTP,
store assertions read the real database, and the leakage assertions cover
response bodies, captured application logs, stored ciphertext columns, and
audit rows.
"""

from __future__ import annotations

import json
import logging
from hashlib import sha256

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
from app.modules.account_providers.activations import ProviderActivationRepository
from app.modules.account_providers.descriptors import ActivationProgram
from app.modules.account_providers.states import ProviderActivationState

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
MUTATION_ACTIONS = ("provider_account_onboarded", "provider_account_deleted", "provider_account_state_changed")
ONBOARD_URL = "/api/provider-accounts/onboard"
LIST_URL = "/api/provider-accounts"


def _state_url(provider: str, account_key: str) -> str:
    return f"/api/provider-accounts/{provider}/{account_key}/state"


async def _set_state(client: AsyncClient, provider: str, account_key: str, state: str):
    return await client.post(_state_url(provider, account_key), json={"state": state})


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
async def test_activation_list_is_scoped_without_credentials(async_client: AsyncClient):
    created = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(provider="antigravity", identitySubject=SUBJECT, idToken=None),
    )
    assert created.status_code == 200, created.text
    async with SessionLocal() as session:
        activations = ProviderActivationRepository(session)
        await activations.set_state(
            "antigravity",
            GEMINI_ACCOUNT_KEY,
            ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION,
            ProviderActivationState.ACTIVATED,
        )
        await activations.set_state(
            "antigravity",
            GEMINI_ACCOUNT_KEY,
            ActivationProgram.ANTIGRAVITY_PROMO,
            ProviderActivationState.PENDING,
        )

    response = await async_client.get("/api/provider-accounts/activations", params={"provider": "antigravity"})

    assert response.status_code == 200, response.text
    assert [(row["program"], row["state"]) for row in response.json()["activations"]] == [
        ("antigravity_account_activation", "activated"),
        ("antigravity_promo", "pending"),
    ]
    for token in PLAINTEXT_TOKENS:
        assert token not in response.text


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
    assert row.refresh_token_encrypted is not None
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
async def test_manual_gemini_import_cannot_claim_verified_key(async_client: AsyncClient):
    key = "gemini-api-" + "a" * 32
    response = await async_client.post(ONBOARD_URL, json=_onboard_payload(accountKey=key))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "gemini_identity_conflict"
    assert key not in response.text and not await _stored_rows()
    assert not await _audit_rows(MUTATION_ACTIONS)
    other = await async_client.post(ONBOARD_URL, json=_onboard_payload(provider="antigravity", accountKey=key))
    assert other.status_code == 200 and other.json()["created"] is True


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
async def test_long_account_key_has_stable_audit_target_across_mutations(async_client: AsyncClient) -> None:
    key = "a" * 512
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload(accountKey=key))
    assert created.status_code == 200
    assert created.json()["account"]["accountKey"] == key
    assert (await _set_state(async_client, "gemini", key, "paused")).status_code == 200
    assert (await async_client.delete(f"{LIST_URL}/gemini/{key}")).status_code == 200
    events = await _audit_rows(MUTATION_ACTIONS)
    assert [event.action for event in events] == [
        "provider_account_onboarded",
        "provider_account_state_changed",
        "provider_account_deleted",
    ]
    expected = f"gemini:sha256:{sha256(key.encode()).hexdigest()}"
    for event in events:
        assert event.target_id == expected
        assert _details(event)["account_key"] == key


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


@pytest.mark.asyncio
async def test_state_transition_round_trip_pause_and_resume(async_client: AsyncClient):
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text

    paused = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "paused")
    assert paused.status_code == 200, paused.text
    body = paused.json()
    assert body["changed"] is True
    assert body["previousState"] == "active"
    assert body["account"]["provider"] == "gemini"
    assert body["account"]["accountKey"] == GEMINI_ACCOUNT_KEY
    assert body["account"]["state"] == "paused"

    listed = await async_client.get(LIST_URL)
    assert listed.json()["accounts"][0]["state"] == "paused"

    resumed = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "active")
    assert resumed.status_code == 200, resumed.text
    body = resumed.json()
    assert body["changed"] is True
    assert body["previousState"] == "paused"
    assert body["account"]["state"] == "active"

    rows = await _stored_rows()
    assert len(rows) == 1
    encryptor = TokenEncryptor()
    assert rows[0].state == "active"
    assert encryptor.decrypt(rows[0].access_token_encrypted) == ACCESS_TOKEN
    assert rows[0].refresh_token_encrypted is not None
    assert encryptor.decrypt(rows[0].refresh_token_encrypted) == REFRESH_TOKEN


@pytest.mark.asyncio
async def test_same_state_transition_is_an_idempotent_no_write(async_client: AsyncClient):
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text
    view_before = created.json()["account"]

    same = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "active")
    assert same.status_code == 200, same.text
    body = same.json()
    assert body["changed"] is False
    assert body["previousState"] == "active"
    assert body["account"]["state"] == "active"
    assert body["account"]["updatedAt"] == view_before["updatedAt"]

    # A paused record repeats the same guarantee: paused -> paused is a
    # no-op, not an undeclared graph move.
    paused = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "paused")
    assert paused.status_code == 200, paused.text
    assert paused.json()["changed"] is True
    paused_again = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "paused")
    assert paused_again.status_code == 200, paused_again.text
    assert paused_again.json()["changed"] is False
    assert paused_again.json()["account"]["state"] == "paused"

    rows = await _stored_rows()
    assert len(rows) == 1
    encryptor = TokenEncryptor()
    assert rows[0].state == "paused"
    assert encryptor.decrypt(rows[0].access_token_encrypted) == ACCESS_TOKEN

    events = await _audit_rows(("provider_account_state_changed",))
    assert [_details(row)["target_state"] for row in events] == ["active", "paused", "paused"]
    assert [_details(row)["previous_state"] for row in events] == ["active", "active", "paused"]


@pytest.mark.asyncio
async def test_declared_reauth_and_terminal_transitions_follow_the_graph(async_client: AsyncClient):
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text

    # active -> reauth_required and back are both declared moves.
    reauth = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "reauth_required")
    assert reauth.status_code == 200, reauth.text
    assert reauth.json()["account"]["state"] == "reauth_required"
    recovered = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "active")
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["account"]["state"] == "active"

    # active -> banned is declared; out of banned only retired exists.
    banned = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "banned")
    assert banned.status_code == 200, banned.text
    assert banned.json()["account"]["state"] == "banned"
    for target in ("active", "paused", "reauth_required"):
        refused = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, target)
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "provider_state_transition_invalid"

    retired = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "retired")
    assert retired.status_code == 200, retired.text
    assert retired.json()["changed"] is True

    # retired is terminal: every move away is refused, a same-state request
    # stays an idempotent no-op.
    for target in ("active", "paused", "banned", "reauth_required"):
        refused = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, target)
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "provider_state_transition_invalid"
    again = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "retired")
    assert again.status_code == 200, again.text
    assert again.json()["changed"] is False

    rows = await _stored_rows()
    assert rows[0].state == "retired"

    events = await _audit_rows(("provider_account_state_changed",))
    # Four completed transitions plus the idempotent retired no-op; the
    # seven refused moves wrote nothing.
    assert [_details(row)["target_state"] for row in events] == [
        "reauth_required",
        "active",
        "banned",
        "retired",
        "retired",
    ]


@pytest.mark.asyncio
async def test_state_transition_reports_missing_and_unknown_safely(async_client: AsyncClient):
    unknown = await _set_state(async_client, "nonexistent", "some-key", "paused")
    assert unknown.status_code == 404, unknown.text
    assert unknown.json()["error"]["code"] == "unknown_provider"

    missing = await _set_state(async_client, "gemini", "absent-key", "paused")
    assert missing.status_code == 404, missing.text
    assert missing.json()["error"]["code"] == "provider_account_not_found"

    undeclared = await _set_state(async_client, "gemini", "absent-key", "exploded")
    assert undeclared.status_code == 422, undeclared.text
    assert undeclared.json()["error"]["code"] == "validation_error"
    assert "exploded" not in undeclared.text

    listed = await async_client.get(LIST_URL)
    assert listed.json() == {"accounts": []}
    assert await _audit_rows(MUTATION_ACTIONS) == []


@pytest.mark.asyncio
async def test_state_transition_requires_admin_and_write_access(async_client: AsyncClient, app_instance: FastAPI):
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text

    app_instance.dependency_overrides[require_dashboard_admin_access] = _deny_admin()
    try:
        denied = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "paused")
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)
    assert denied.status_code == 403, denied.text
    assert denied.json()["error"]["code"] == "permission_denied"

    app_instance.dependency_overrides[require_dashboard_write_access] = _deny_write()
    try:
        read_only = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "paused")
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_write_access, None)
    assert read_only.status_code == 403, read_only.text
    assert read_only.json()["error"]["code"] == "read_only_access"

    events = await _audit_rows(("provider_account_state_changed",))
    assert events == []
    rows = await _stored_rows()
    assert rows[0].state == "active"


@pytest.mark.asyncio
async def test_state_transitions_never_carry_token_material(async_client: AsyncClient, caplog):
    caplog.set_level(logging.DEBUG)
    created = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert created.status_code == 200, created.text

    pause = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "paused")
    assert pause.status_code == 200, pause.text
    same = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "paused")
    assert same.status_code == 200, same.text
    resume = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "active")
    assert resume.status_code == 200, resume.text
    banned = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "banned")
    assert banned.status_code == 200, banned.text
    refused = await _set_state(async_client, "gemini", GEMINI_ACCOUNT_KEY, "paused")
    assert refused.status_code == 409, refused.text
    unknown = await _set_state(async_client, "nonexistent", GEMINI_ACCOUNT_KEY, "paused")
    assert unknown.status_code == 404, unknown.text
    missing = await _set_state(async_client, "gemini", "absent-key", "paused")
    assert missing.status_code == 404, missing.text

    rows = await _stored_rows()
    assert rows, "expected a stored provider account row to inspect ciphertext"
    ciphertext_strings: list[str] = []
    for row in rows:
        assert row.state == "banned"
        encryptor = TokenEncryptor()
        assert encryptor.decrypt(row.access_token_encrypted) == ACCESS_TOKEN
        assert row.refresh_token_encrypted is not None
        assert encryptor.decrypt(row.refresh_token_encrypted) == REFRESH_TOKEN
        for column in (row.access_token_encrypted, row.refresh_token_encrypted, row.id_token_encrypted):
            if column is None:
                continue
            for token in PLAINTEXT_TOKENS:
                assert token.encode() not in column
            ciphertext_strings.append(column.decode("ascii"))

    events = await _audit_rows(("provider_account_state_changed",))
    assert events
    for row in events:
        assert row.target_type == "provider_account"
        assert row.target_id == f"gemini:{GEMINI_ACCOUNT_KEY}"
        assert set(_details(row)) == {"provider", "account_key", "previous_state", "target_state"}

    rendered = "\n".join(
        [created.text, pause.text, same.text, resume.text, banned.text, refused.text, unknown.text, missing.text]
    )
    for token in PLAINTEXT_TOKENS:
        assert token not in rendered
        assert token not in caplog.text
        for row in events:
            assert token not in f"{row.target_id} {row.details}"
    for ciphertext in ciphertext_strings:
        assert ciphertext not in rendered
        assert ciphertext not in caplog.text


@pytest.mark.asyncio
async def test_onboard_without_refresh_token_lands_null_refresh_for_profile_optional(async_client: AsyncClient):
    created = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(
            provider="cursor",
            accountKey="cursor-acct-1",
            identitySubject="cursor-sub-1",
            email=None,
            displayName=None,
            idToken=None,
            refreshToken=None,
        ),
    )
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["created"] is True
    account = body["account"]
    assert account["provider"] == "cursor"
    assert account["state"] == "active"
    # The response schema is unchanged: identity, metadata, lifecycle and
    # timestamps only, no credential field.
    assert set(account) == {
        "provider",
        "accountKey",
        "state",
        "email",
        "displayName",
        "identitySubject",
        "lastRefresh",
        "createdAt",
        "updatedAt",
    }

    rows = await _stored_rows()
    assert len(rows) == 1
    assert rows[0].refresh_token_encrypted is None
    encryptor = TokenEncryptor()
    assert encryptor.decrypt(rows[0].access_token_encrypted) == ACCESS_TOKEN
    assert ACCESS_TOKEN not in created.text


@pytest.mark.asyncio
async def test_onboard_without_refresh_token_is_refused_for_profile_required(async_client: AsyncClient):
    refused = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(refreshToken=None),
    )
    assert refused.status_code == 400, refused.text
    body = refused.json()
    error = body.get("error", body)
    assert error["code"] == "incomplete_provider_account_credentials"
    assert REFRESH_TOKEN not in refused.text
    assert await _stored_rows() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["gemini", "cursor"])
async def test_onboard_blank_refresh_token_is_refused_for_every_profile(async_client: AsyncClient, provider: str):
    refused = await async_client.post(
        ONBOARD_URL,
        json=_onboard_payload(
            provider=provider,
            accountKey=f"{provider}-acct-blank",
            refreshToken="   ",
        ),
    )
    assert refused.status_code == 400, refused.text
    body = refused.json()
    error = body.get("error", body)
    assert error["code"] == "incomplete_provider_account_credentials"
    assert await _stored_rows() == []
