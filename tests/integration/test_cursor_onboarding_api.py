import asyncio
import json
from collections.abc import Callable
from hashlib import sha256
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dependencies import require_dashboard_admin_access, require_dashboard_write_access
from app.core.clients import cursor
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardPermissionError
from app.db.models import AuditLog, ProviderAccount
from app.db.session import SessionLocal
from app.modules.account_providers.onboarding import ProviderAccountOnboardingService
from app.modules.model_sources.repository import ModelSourcesRepository

pytestmark = pytest.mark.integration
URL = "/api/provider-accounts/cursor/onboard"
KEY = "  team/opaque  "
API_KEY = "synthetic-cursor-api-secret"
TOKEN = "synthetic-cursor-access-secret"
ROTATED = "synthetic-cursor-rotated-secret"
TEXT = "untrusted-provider-message"
PAYLOAD = {"accountKey": KEY, "apiKey": API_KEY}


@pytest.fixture(autouse=True)
def personal_key(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    owner = AsyncMock(return_value=cursor.CursorUser(42, "owner@example.org"))
    monkeypatch.setattr(cursor, "fetch_user", owner)
    monkeypatch.setattr(cursor, "list_cursor_models", AsyncMock(return_value=("code-small",)))
    return owner


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> tuple[AsyncMock, AsyncMock]:
    exchange = AsyncMock(side_effect=[cursor.CursorExchangeResult(TOKEN), cursor.CursorExchangeResult(ROTATED)])
    proof = AsyncMock(
        return_value=cursor.CursorUsageSnapshot(
            billing_cycle_start_ms=100,
            billing_cycle_end_ms=200,
            enabled=False,
            display_message=TEXT,
            plan_usage=cursor.CursorPlanUsage(
                included_spend=12, remaining=8, total_percent_used=60.0, bonus_tooltip=TEXT
            ),
            spend_limit_usage=cursor.CursorSpendLimitUsage(pooled_limit=50, limit_type=TEXT),
        )
    )
    monkeypatch.setattr(cursor, "exchange_user_api_key", exchange)
    monkeypatch.setattr(cursor, "fetch_current_period_usage", proof)
    return exchange, proof


async def test_cursor_personal_key_only(async_client: AsyncClient, upstream: tuple[AsyncMock, AsyncMock]) -> None:
    first = await async_client.post(URL, json={"apiKey": API_KEY})
    assert first.status_code == 200
    identity = first.json()["account"]
    assert identity["accountKey"] == "cursor-user-42"
    assert identity["identitySubject"] == "cursor:user:42" and identity["email"] == "owner@example.org"
    assert first.json()["created"] is True
    second = await async_client.post(URL, json={"apiKey": "another-personal-key"})
    assert second.status_code == 200 and second.json()["created"] is False
    assert second.json()["account"]["accountKey"] == identity["accountKey"]
    async with SessionLocal() as session:
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert row.email == "owner@example.org" and row.identity_subject == "cursor:user:42"
        assert TokenEncryptor().decrypt(row.access_token_encrypted) == ROTATED
    _assert_safe(first.text + second.text)


async def test_verified_owner_preserves_alias_and_pause(
    async_client: AsyncClient, upstream: tuple[AsyncMock, AsyncMock], personal_key: AsyncMock
) -> None:
    first = await async_client.post(URL, json={**PAYLOAD, "accountKey": "work"})
    assert first.status_code == 200
    personal_key.assert_awaited_once_with(api_key=API_KEY, allow_direct_egress=True)
    pause = await async_client.post("/api/provider-accounts/cursor/work/state", json={"state": "paused"})
    assert pause.status_code == 200
    personal_key.return_value = cursor.CursorUser(42, "new@example.org")
    again = await async_client.post(URL, json={"apiKey": "second-user-key"})
    assert again.status_code == 200 and again.json()["created"] is False
    assert again.json()["previousState"] == "paused"
    listing = await async_client.get("/api/provider-accounts?provider=cursor")
    (account,) = listing.json()["accounts"]
    assert (account["state"], account["accountKey"], account["email"]) == ("paused", "work", "new@example.org")


@pytest.mark.parametrize("failure", ["error", "empty", "reflected", "storage"])
async def test_catalog_failure_preserves_working_connection(
    async_client: AsyncClient,
    upstream: tuple[AsyncMock, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    first = await async_client.post(URL, json=PAYLOAD)
    assert first.status_code == 200
    before = (await async_client.get("/api/provider-accounts")).json()
    before_sources = (await async_client.get("/api/model-sources/")).json()
    catalog = AsyncMock(return_value=("different-model",))
    if failure == "error":
        catalog.side_effect = cursor.CursorClientError("invalid_response", TEXT)
    elif failure == "empty":
        catalog.return_value = ()
    elif failure == "reflected":
        catalog.return_value = (f"model-{ROTATED}",)
    monkeypatch.setattr(cursor, "list_cursor_models", catalog)
    with monkeypatch.context() as changes:
        if failure == "storage":
            changes.setattr(
                ModelSourcesRepository, "cursor_configuration", AsyncMock(side_effect=SQLAlchemyError(TEXT))
            )
        result = await async_client.post(URL, json=PAYLOAD)
    assert result.status_code == (503 if failure == "storage" else 502)
    code = "cursor_onboarding_unavailable" if failure == "storage" else "cursor_catalog_unavailable"
    assert result.json()["error"]["code"] == code
    assert (await async_client.get("/api/provider-accounts")).json() == before
    assert (await async_client.get("/api/model-sources/")).json() == before_sources
    async with SessionLocal() as session:
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert TokenEncryptor().decrypt(row.access_token_encrypted) == TOKEN
    assert len(await _audits()) == 1
    _assert_safe(result.text + caplog.text)


@pytest.mark.parametrize(("next_user", "alias"), [(43, "work"), (42, "other")])
async def test_verified_owner_or_alias_mismatch_keeps_grant(
    async_client: AsyncClient,
    upstream: tuple[AsyncMock, AsyncMock],
    personal_key: AsyncMock,
    next_user: int,
    alias: str,
) -> None:
    first = await async_client.post(URL, json={**PAYLOAD, "accountKey": "work"})
    assert first.status_code == 200
    personal_key.return_value = cursor.CursorUser(next_user, "owner@example.org")
    refusal = await async_client.post(URL, json={**PAYLOAD, "accountKey": alias})
    assert refusal.status_code == 409 and refusal.json()["error"]["code"] == "cursor_identity_conflict"
    async with SessionLocal() as session:
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert row.account_key == "work" and TokenEncryptor().decrypt(row.access_token_encrypted) == TOKEN
    assert len(await _audits()) == 1
    _assert_safe(refusal.text)


async def test_same_display_email_never_merges_two_personal_owners(
    async_client: AsyncClient, upstream: tuple[AsyncMock, AsyncMock], personal_key: AsyncMock
) -> None:
    first = await async_client.post(URL, json={"apiKey": API_KEY})
    personal_key.return_value = cursor.CursorUser(43, "owner@example.org")
    second = await async_client.post(URL, json={"apiKey": "second-user-key"})
    assert first.status_code == second.status_code == 200
    assert first.json()["account"]["accountKey"] != second.json()["account"]["accountKey"]
    assert second.json()["created"] is True


async def test_generic_cursor_import_cannot_replace_or_spoof_verified_owner(
    async_client: AsyncClient, upstream: tuple[AsyncMock, AsyncMock]
) -> None:
    first = await async_client.post(URL, json={**PAYLOAD, "accountKey": "work"})
    assert first.status_code == 200
    for alias, subject in (("work", None), ("other", "cursor:user:43"), ("cursor-user-43", None)):
        result = await async_client.post(
            "/api/provider-accounts/onboard",
            json={"provider": "cursor", "accessToken": ROTATED, "accountKey": alias, "identitySubject": subject},
        )
        assert result.status_code == 409 and result.json()["error"]["code"] == "cursor_identity_conflict"
    async with SessionLocal() as session:
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert row.account_key == "work" and TokenEncryptor().decrypt(row.access_token_encrypted) == TOKEN
    assert len(await _audits()) == 1


async def test_unverified_legacy_record_is_not_adopted_or_duplicated(
    async_client: AsyncClient, upstream: tuple[AsyncMock, AsyncMock]
) -> None:
    legacy = await async_client.post(
        "/api/provider-accounts/onboard", json={"provider": "cursor", "accessToken": "old", "accountKey": "work"}
    )
    assert legacy.status_code == 200
    for body in ({"apiKey": API_KEY}, {**PAYLOAD, "accountKey": "work"}):
        refusal = await async_client.post(URL, json=body)
        assert refusal.status_code == 409 and refusal.json()["error"]["code"] == "cursor_identity_conflict"
    async with SessionLocal() as session:
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert row.account_key == "work" and TokenEncryptor().decrypt(row.access_token_encrypted) == "old"
    assert len(await _audits()) == 1


async def test_concurrent_aliases_cannot_create_duplicate_cursor_owners(
    async_client: AsyncClient, upstream: tuple[AsyncMock, AsyncMock]
) -> None:
    answers = await asyncio.gather(*(async_client.post(URL, json={**PAYLOAD, "accountKey": key}) for key in ("a", "b")))
    assert sorted(result.status_code for result in answers) == [200, 409]
    async with SessionLocal() as session:
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert row.account_key in ("a", "b") and row.identity_subject == "cursor:user:42"
    assert len(await _audits()) == 1


async def test_user_verification_failure_never_exchanges_or_writes(
    async_client: AsyncClient, upstream: tuple[AsyncMock, AsyncMock], personal_key: AsyncMock
) -> None:
    personal_key.side_effect = cursor.CursorClientError("cursor_user_identity_required", "Personal key required")
    response = await async_client.post(URL, json={"apiKey": API_KEY})
    assert response.status_code == 502 and response.json()["error"]["code"] == "cursor_user_identity_required"
    for call in upstream:
        call.assert_not_awaited()
    await _assert_no_mutation()
    _assert_safe(response.text)


async def test_cursor_onboard(
    async_client: AsyncClient, upstream: tuple[AsyncMock, AsyncMock], caplog: pytest.LogCaptureFixture
):
    first = await async_client.post(URL, json=PAYLOAD)
    assert first.status_code == 200
    body = first.json()
    assert body["created"] is True and body["previousState"] is None
    account = body["account"]
    assert (account["provider"], account["accountKey"], account["state"]) == ("cursor", KEY, "active")
    assert account["identitySubject"] == "cursor:user:42" and account["createdAt"]
    usage = body["usage"]
    assert (usage["billingCycleStartMs"], usage["billingCycleEndMs"], usage["enabled"]) == (100, 200, False)
    assert usage["planUsage"]["includedSpend"] == 12
    assert usage["planUsage"]["remaining"] == 8
    assert usage["planUsage"]["totalPercentUsed"] == 60.0
    assert usage["spendLimitUsage"]["pooledLimit"] == 50
    assert "bonusTooltip" not in usage["planUsage"] and "limitType" not in usage["spendLimitUsage"]
    upstream[0].assert_awaited_once_with(api_key=API_KEY, allow_direct_egress=True)
    upstream[1].assert_awaited_once_with(access_token=TOKEN, allow_direct_egress=True)
    second = await async_client.post(URL, json=PAYLOAD)
    assert second.status_code == 200
    assert second.json()["created"] is False and second.json()["previousState"] == "active"
    upstream[1].assert_awaited_with(access_token=ROTATED, allow_direct_egress=True)
    async with SessionLocal() as session:
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert (row.provider_key, row.account_key, row.state) == ("cursor", KEY, "active")
        assert (
            row.identity_subject == "cursor:user:42"
            and row.refresh_token_encrypted is None
            and row.id_token_encrypted is None
        )
        assert TokenEncryptor().decrypt(row.access_token_encrypted) == ROTATED
        assert ROTATED.encode() not in row.access_token_encrypted
        row.state = "banned"
        await session.commit()
    upstream[0].side_effect = None
    upstream[0].return_value = cursor.CursorExchangeResult(TOKEN)
    refused = await async_client.post(URL, json=PAYLOAD)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "provider_state_transition_invalid"
    async with SessionLocal() as session:
        (stored,) = (await session.scalars(select(ProviderAccount))).all()
        assert stored.state == "banned" and stored.access_token_encrypted == row.access_token_encrypted
    events = await _audits()
    assert len(events) == 2
    for event, created, previous in zip(events, [True, False], [None, "active"], strict=True):
        assert event.action == "cursor_provider_account_onboarded"
        assert event.actor_role_slug == "admin"
        assert (event.target_type, event.target_id) == ("provider_account", f"cursor:{KEY}")
        assert event.details is not None
        assert json.loads(event.details) == {
            "provider": "cursor",
            "account_key": KEY,
            "created": created,
            "previous_state": previous,
        }
    rendered = first.text + second.text + refused.text + caplog.text + str([(e.target_id, e.details) for e in events])
    assert row.access_token_encrypted.decode() not in rendered
    _assert_safe(rendered)


@pytest.mark.parametrize("length", [121, 122])
async def test_cursor_audit_target_boundary(
    length: int, async_client: AsyncClient, upstream: tuple[AsyncMock, AsyncMock]
) -> None:
    key = "я" * length
    response = await async_client.post(URL, json={**PAYLOAD, "accountKey": key})
    assert response.status_code == 200
    assert response.json()["account"]["accountKey"] == key
    async with SessionLocal() as session:
        (row,) = (await session.scalars(select(ProviderAccount))).all()
        assert row.account_key == key
    (event,) = await _audits()
    assert event.action == "cursor_provider_account_onboarded"
    assert event.target_id is not None and len(event.target_id) <= 128
    expected = f"cursor:{key}" if length == 121 else f"cursor:sha256:{sha256(key.encode()).hexdigest()}"
    assert event.target_id == expected
    assert event.details is not None and json.loads(event.details)["account_key"] == key


async def _audits() -> list[AuditLog]:
    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        return list(
            await session.scalars(
                select(AuditLog).where(AuditLog.target_type == "provider_account").order_by(AuditLog.id)
            )
        )


def _assert_safe(rendered: str) -> None:
    for value in (API_KEY, TOKEN, ROTATED, TEXT, "apiKey", "accessToken", "refreshToken", "idToken"):
        assert value not in rendered


async def _assert_no_mutation() -> None:
    assert not await _audits()
    async with SessionLocal() as session:
        assert not (await session.scalars(select(ProviderAccount))).all()


@pytest.mark.parametrize(
    ("stage", "code", "message"),
    [
        (0, "unauthenticated", "Cursor API key exchange failed"),
        (1, "invalid_response", "Cursor usage response is missing or has invalid planUsage"),
    ],
)
async def test_upstream_error(
    stage: int,
    code: str,
    message: str,
    async_client: AsyncClient,
    upstream: tuple[AsyncMock, AsyncMock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    upstream[stage].side_effect = cursor.CursorClientError(code, message)
    response = await async_client.post(URL, json=PAYLOAD)
    assert response.status_code == 502
    assert response.json() == {"error": {"code": code, "message": message}}
    assert [call.await_count for call in upstream] == [1, stage]
    await _assert_no_mutation()
    _assert_safe(response.text + caplog.text)


async def test_storage_failure_does_not_log_sql_credentials(
    async_client: AsyncClient,
    upstream: tuple[AsyncMock, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ciphertext = "synthetic-cursor-ciphertext-parameter"
    monkeypatch.setattr(
        ProviderAccountOnboardingService,
        "onboard_account",
        AsyncMock(side_effect=SQLAlchemyError(f"INSERT failed with parameters {TOKEN} {ciphertext}")),
    )

    response = await async_client.post(URL, json=PAYLOAD)

    assert response.status_code == 503
    assert response.json() == {
        "error": {"code": "cursor_onboarding_unavailable", "message": "Cursor account could not be stored"}
    }
    await _assert_no_mutation()
    rendered = response.text + caplog.text
    assert ciphertext not in rendered
    _assert_safe(rendered)


async def test_refresh_failure_does_not_commit_or_log_credentials(
    async_client: AsyncClient,
    upstream: tuple[AsyncMock, AsyncMock],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ciphertext = "synthetic-cursor-refresh-ciphertext"
    original_refresh = AsyncSession.refresh

    async def fail_refresh(*args: object, **kwargs: object) -> None:
        raise SQLAlchemyError(f"refresh failed with parameters {TOKEN} {ciphertext}")

    monkeypatch.setattr(AsyncSession, "refresh", fail_refresh)
    response = await async_client.post(URL, json=PAYLOAD)
    monkeypatch.setattr(AsyncSession, "refresh", original_refresh)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "cursor_onboarding_unavailable"
    await _assert_no_mutation()
    rendered = response.text + caplog.text
    assert ciphertext not in rendered
    _assert_safe(rendered)


@pytest.mark.parametrize(
    "payload",
    [
        {"accountKey": " \t", "apiKey": API_KEY},
        {"accountKey": KEY, "apiKey": "\n"},
        {"accountKey": None, "apiKey": API_KEY},
        {**PAYLOAD, "accessToken": TOKEN},
        {"account_key": KEY, "api_key": API_KEY},
    ],
)
async def test_validation(
    payload: dict[str, str | None],
    personal_key: AsyncMock,
    async_client: AsyncClient,
    upstream: tuple[AsyncMock, AsyncMock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    response = await async_client.post(URL, json=payload)
    assert response.status_code == 422
    personal_key.assert_not_awaited()
    assert response.json() == {"error": {"code": "validation_error", "message": "Invalid request payload"}}
    for call in upstream:
        call.assert_not_awaited()
    await _assert_no_mutation()
    _assert_safe(response.text + caplog.text)


@pytest.mark.parametrize(
    ("dependency", "code"),
    [(require_dashboard_admin_access, "permission_denied"), (require_dashboard_write_access, "read_only_access")],
)
async def test_access(
    dependency: Callable[..., object],
    code: str,
    personal_key: AsyncMock,
    app_instance: FastAPI,
    async_client: AsyncClient,
    upstream: tuple[AsyncMock, AsyncMock],
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def deny() -> None:
        raise DashboardPermissionError("Denied", code=code)

    app_instance.dependency_overrides[dependency] = deny
    response = await async_client.post(URL, json=PAYLOAD)
    assert response.status_code == 403 and response.json()["error"]["code"] == code
    personal_key.assert_not_awaited()
    for call in upstream:
        call.assert_not_awaited()
    await _assert_no_mutation()
    _assert_safe(response.text + caplog.text)
