"""Route-level coverage for the operator-assisted Antigravity promo surface.

Every test drives the real `/api/provider-accounts/antigravity/promo` routes
over the shared test application with the real database and the real
`AntigravityPromoActivationService`: the entitlement probe seam is injected
through the router's dependency override, so no test reaches the network.
Focus: start issues only the official plans URL and one pending write;
complete activates only on an explicit `confirmed: true` plus a probe-proven
entitlement; a missing confirmation, an unproven entitlement and a probe
failure keep the record without writes; repeats are idempotent; the routes
require admin and write access; each request audits exactly one
identity-plus-outcome event; and no response, log or audit row carries
credential, project-id or payment material.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select

from app.core.audit.service import drain_audit_log_tasks
from app.core.auth.dashboard_access import DashboardPrincipal, admin_principal
from app.core.auth.dashboard_mode import DashboardAuthMode
from app.core.auth.dependencies import (
    require_dashboard_admin_access,
    require_dashboard_write_access,
)
from app.core.clients.antigravity import (
    ANTIGRAVITY_TRANSPORT_ERROR_CODE,
    ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE,
    AntigravityClientError,
    AntigravityEligibilityVerdict,
)
from app.core.crypto import TokenEncryptor
from app.core.exceptions import DashboardPermissionError
from app.db.models import AuditLog, ProviderAccount, ProviderActivation
from app.db.session import SessionLocal
from app.modules.account_providers.activations import ProviderActivationRepository
from app.modules.account_providers.antigravity_activation import (
    AntigravityActivationEvidence,
    AntigravityActivationProbeOptions,
)
from app.modules.account_providers.api import get_antigravity_promo_probe
from app.modules.account_providers.descriptors import ActivationProgram, ProviderKey
from app.modules.account_providers.repository import ProviderAccountCredentials
from app.modules.account_providers.states import ProviderActivationState

pytestmark = pytest.mark.integration

ACCOUNT_KEY = "acct-antigravity-promo"
SUBJECT = "sub-antigravity-promo"
ACCESS_TOKEN = "promo-access-secret"
REFRESH_TOKEN = "promo-refresh-secret"
ID_TOKEN = "promo-id-secret"
PLAINTEXT_TOKENS = (ACCESS_TOKEN, REFRESH_TOKEN, ID_TOKEN)
CAMPAIGN = "launch-q1"
OPERATOR_ACTOR = "ops-lead-1"
PLANS_URL = "https://one.google.com/about/google-ai-plans/"
CATALOG = ("gemini-3-pro", "gemini-3-flash")
PROMO_START_URL = f"/api/provider-accounts/antigravity/promo/{ACCOUNT_KEY}/start"
PROMO_COMPLETE_URL = f"/api/provider-accounts/antigravity/promo/{ACCOUNT_KEY}/complete"
ONBOARD_URL = "/api/provider-accounts/onboard"
PROMO_AUDIT_ACTIONS = ("provider_account_promo_started", "provider_account_promo_completed")
RESPONSE_FIELDS = {"outcome", "changed", "plansUrl", "campaignReference", "denialReason", "catalogModelCount"}


def _onboard_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "provider": "antigravity",
        "accountKey": ACCOUNT_KEY,
        "identitySubject": SUBJECT,
        "email": "user@gmail.com",
        "accessToken": ACCESS_TOKEN,
        "refreshToken": REFRESH_TOKEN,
        "idToken": ID_TOKEN,
    }
    payload.update(overrides)
    return payload


def _evidence(
    verdict: AntigravityEligibilityVerdict,
    *,
    denial_reason: str | None = None,
    catalog: tuple[str, ...] = CATALOG,
) -> AntigravityActivationEvidence:
    confirmed = verdict is AntigravityEligibilityVerdict.CONFIRMED
    return AntigravityActivationEvidence(
        verdict=verdict,
        denial_reason=denial_reason,
        project_id="proj-promo-1" if confirmed else None,
        tier_id="tier-pro" if confirmed else None,
        catalog_model_ids=catalog if confirmed else (),
    )


class _RecordingProbe:
    """Injected probe double that records every call it receives."""

    def __init__(
        self,
        evidence: AntigravityActivationEvidence | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self._evidence = evidence
        self._error = error
        self.calls: list[tuple[ProviderAccountCredentials, AntigravityActivationProbeOptions]] = []

    def set_evidence(self, evidence: AntigravityActivationEvidence) -> None:
        self._evidence = evidence
        self._error = None

    def set_error(self, error: BaseException) -> None:
        self._error = error

    async def __call__(
        self, credentials: ProviderAccountCredentials, options: AntigravityActivationProbeOptions
    ) -> AntigravityActivationEvidence:
        self.calls.append((credentials, options))
        if self._error is not None:
            raise self._error
        assert self._evidence is not None, "unexpected probe call"
        return self._evidence


@pytest.fixture
def probe() -> _RecordingProbe:
    return _RecordingProbe()


@pytest.fixture
def install_probe(app_instance: FastAPI, probe: _RecordingProbe) -> Iterator[_RecordingProbe]:
    app_instance.dependency_overrides[get_antigravity_promo_probe] = lambda: probe
    yield probe
    app_instance.dependency_overrides.pop(get_antigravity_promo_probe, None)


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


def _principal_as(actor: str):
    async def _principal() -> DashboardPrincipal:
        return admin_principal(auth_mode=DashboardAuthMode.TRUSTED_HEADER, actor=actor)

    return _principal


async def _stored_account() -> ProviderAccount:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderAccount))
        rows = list(result.scalars().all())
    assert len(rows) == 1, "expected exactly one stored provider account"
    return rows[0]


async def _activation_rows() -> list[ProviderActivation]:
    async with SessionLocal() as session:
        result = await session.execute(select(ProviderActivation))
        return list(result.scalars().all())


async def _promo_state() -> str:
    async with SessionLocal() as session:
        activations = ProviderActivationRepository(session)
        state = await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ActivationProgram.ANTIGRAVITY_PROMO)
        assert isinstance(state, ProviderActivationState)
        return state.value


async def _audit_rows() -> list[AuditLog]:
    """Every promo audit row, in write order; other actions stay filtered out."""

    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        result = await session.execute(
            select(AuditLog).where(AuditLog.action.in_(PROMO_AUDIT_ACTIONS)).order_by(AuditLog.id)
        )
        return list(result.scalars().all())


def _details(row: AuditLog) -> dict[str, object]:
    assert row.details is not None
    return json.loads(row.details)


@pytest.mark.asyncio
async def test_start_creates_pending_record_with_the_official_url_only(async_client: AsyncClient, install_probe):
    missing = await async_client.post(PROMO_START_URL)
    assert missing.status_code == 404, missing.text
    assert missing.json()["error"]["code"] == "provider_account_not_found"
    assert await _audit_rows() == []
    assert await _activation_rows() == []

    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text

    started = await async_client.post(PROMO_START_URL)
    assert started.status_code == 200, started.text
    body = started.json()
    assert body == {
        "outcome": "pending",
        "changed": True,
        "plansUrl": PLANS_URL,
        "campaignReference": None,
        "denialReason": None,
        "catalogModelCount": 0,
    }
    assert await _promo_state() == "pending"
    assert install_probe.calls == []

    rows = await _audit_rows()
    assert [row.action for row in rows] == ["provider_account_promo_started"]
    assert rows[0].target_type == "provider_account"
    assert rows[0].target_id == f"antigravity:{ACCOUNT_KEY}"
    assert _details(rows[0]) == {
        "provider": "antigravity",
        "program": "antigravity_promo",
        "outcome": "pending",
        "changed": True,
    }
    for token in PLAINTEXT_TOKENS:
        assert token not in started.text


@pytest.mark.asyncio
async def test_complete_with_both_factors_activates_exactly_once(async_client: AsyncClient, install_probe):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    started = await async_client.post(PROMO_START_URL)
    assert started.status_code == 200, started.text
    install_probe.set_evidence(_evidence(AntigravityEligibilityVerdict.CONFIRMED))

    completed = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True, "campaignReference": CAMPAIGN})
    assert completed.status_code == 200, completed.text
    body = completed.json()
    assert body["outcome"] == "activated"
    assert body["changed"] is True
    assert body["campaignReference"] == CAMPAIGN
    assert body["plansUrl"] is None
    assert body["denialReason"] is None
    assert body["catalogModelCount"] == len(CATALOG)
    assert set(body) == RESPONSE_FIELDS
    assert "projectId" not in completed.text and "tierId" not in completed.text
    assert "verdict" not in completed.text
    for token in PLAINTEXT_TOKENS:
        assert token not in completed.text

    assert await _promo_state() == "activated"
    activations = await _activation_rows()
    assert [(row.program, row.state) for row in activations] == [("antigravity_promo", "activated")]

    account = await _stored_account()
    assert account.state == "active"
    encryptor = TokenEncryptor()
    assert encryptor.decrypt(account.access_token_encrypted) == ACCESS_TOKEN
    assert account.refresh_token_encrypted is not None
    assert encryptor.decrypt(account.refresh_token_encrypted) == REFRESH_TOKEN

    assert len(install_probe.calls) == 1
    credentials, options = install_probe.calls[0]
    assert credentials.access_token == ACCESS_TOKEN
    assert isinstance(options, AntigravityActivationProbeOptions)

    rows = await _audit_rows()
    assert [row.action for row in rows] == ["provider_account_promo_started", "provider_account_promo_completed"]
    assert _details(rows[1]) == {
        "provider": "antigravity",
        "program": "antigravity_promo",
        "outcome": "activated",
        "changed": True,
    }
    for row in rows:
        assert CAMPAIGN not in f"{row.target_id} {row.details}"


@pytest.mark.asyncio
async def test_complete_without_explicit_confirmation_refuses_without_probe(async_client: AsyncClient, install_probe):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    started = await async_client.post(PROMO_START_URL)
    assert started.status_code == 200, started.text

    absent = await async_client.post(PROMO_COMPLETE_URL, json={})
    assert absent.status_code == 200, absent.text
    assert absent.json() == {
        "outcome": "confirmation_refused",
        "changed": False,
        "plansUrl": None,
        "campaignReference": None,
        "denialReason": None,
        "catalogModelCount": 0,
    }
    explicit_false = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": False})
    assert explicit_false.status_code == 200, explicit_false.text
    assert explicit_false.json()["outcome"] == "confirmation_refused"

    assert await _promo_state() == "pending"
    assert install_probe.calls == []
    rows = await _audit_rows()
    assert [row.action for row in rows] == [
        "provider_account_promo_started",
        "provider_account_promo_completed",
        "provider_account_promo_completed",
    ]
    assert [_details(row)["outcome"] for row in rows] == ["pending", "confirmation_refused", "confirmation_refused"]


@pytest.mark.asyncio
async def test_entitlement_pending_keeps_promo_pending_without_new_url(async_client: AsyncClient, install_probe):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    started = await async_client.post(PROMO_START_URL)
    assert started.status_code == 200, started.text
    install_probe.set_evidence(_evidence(AntigravityEligibilityVerdict.MISSING_PROJECT))

    first = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["outcome"] == "entitlement_pending"
    assert body["changed"] is False
    assert body["plansUrl"] is None
    assert body["catalogModelCount"] == 0
    assert await _promo_state() == "pending"

    install_probe.set_evidence(_evidence(AntigravityEligibilityVerdict.INELIGIBLE, denial_reason="INELIGIBLE_ACCOUNT"))
    second = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True})
    assert second.status_code == 200, second.text
    assert second.json()["outcome"] == "entitlement_pending"
    assert second.json()["denialReason"] == "INELIGIBLE_ACCOUNT"
    assert await _promo_state() == "pending"

    install_probe.set_evidence(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
    third = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True})
    assert third.status_code == 200, third.text
    assert third.json()["outcome"] == "activated"
    assert third.json()["changed"] is True
    assert await _promo_state() == "activated"
    assert len(install_probe.calls) == 3

    rows = await _audit_rows()
    assert [_details(row)["outcome"] for row in rows] == [
        "pending",
        "entitlement_pending",
        "entitlement_pending",
        "activated",
    ]


@pytest.mark.asyncio
async def test_repeats_stay_idempotent(async_client: AsyncClient, install_probe):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text

    first_start = await async_client.post(PROMO_START_URL)
    assert first_start.status_code == 200, first_start.text
    assert first_start.json()["changed"] is True
    second_start = await async_client.post(PROMO_START_URL)
    assert second_start.status_code == 200, second_start.text
    assert second_start.json() == {
        "outcome": "pending",
        "changed": False,
        "plansUrl": PLANS_URL,
        "campaignReference": None,
        "denialReason": None,
        "catalogModelCount": 0,
    }
    assert (await _activation_rows())[0].state == "pending"

    install_probe.set_evidence(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
    completed = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True})
    assert completed.status_code == 200, completed.text
    assert completed.json()["outcome"] == "activated"

    repeat = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True})
    assert repeat.status_code == 200, repeat.text
    body = repeat.json()
    assert body["outcome"] == "already_activated"
    assert body["changed"] is False
    assert body["plansUrl"] is None
    assert body["campaignReference"] is None
    restart = await async_client.post(PROMO_START_URL)
    assert restart.status_code == 200, restart.text
    assert restart.json()["outcome"] == "already_activated"
    assert restart.json()["plansUrl"] is None

    assert len(install_probe.calls) == 1
    assert await _promo_state() == "activated"
    assert len(await _activation_rows()) == 1

    rows = await _audit_rows()
    assert [row.action for row in rows] == [
        "provider_account_promo_started",
        "provider_account_promo_started",
        "provider_account_promo_completed",
        "provider_account_promo_completed",
        "provider_account_promo_started",
    ]
    assert [_details(row)["outcome"] for row in rows] == [
        "pending",
        "pending",
        "activated",
        "already_activated",
        "already_activated",
    ]


@pytest.mark.asyncio
async def test_promo_routes_require_admin_and_write_access(
    async_client: AsyncClient, app_instance: FastAPI, install_probe
):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text

    app_instance.dependency_overrides[require_dashboard_admin_access] = _deny_admin()
    try:
        denied_start = await async_client.post(PROMO_START_URL)
        denied_complete = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True})
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)
    assert denied_start.status_code == 403, denied_start.text
    assert denied_start.json()["error"]["code"] == "permission_denied"
    assert denied_complete.status_code == 403, denied_complete.text

    app_instance.dependency_overrides[require_dashboard_write_access] = _deny_write()
    try:
        read_only_start = await async_client.post(PROMO_START_URL)
        read_only_complete = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True})
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_write_access, None)
    assert read_only_start.status_code == 403, read_only_start.text
    assert read_only_start.json()["error"]["code"] == "read_only_access"
    assert read_only_complete.status_code == 403, read_only_complete.text

    assert await _promo_state() == "not_activated"
    assert await _audit_rows() == []
    assert install_probe.calls == []


@pytest.mark.asyncio
async def test_audit_carries_principal_identity_and_outcome_only(
    async_client: AsyncClient, app_instance: FastAPI, install_probe
):
    app_instance.dependency_overrides[require_dashboard_admin_access] = _principal_as(OPERATOR_ACTOR)
    try:
        onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
        assert onboarded.status_code == 200, onboarded.text
        started = await async_client.post(PROMO_START_URL)
        assert started.status_code == 200, started.text
        install_probe.set_evidence(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        completed = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True, "campaignReference": CAMPAIGN})
        assert completed.status_code == 200, completed.text
        assert completed.json()["outcome"] == "activated"
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)

    rows = await _audit_rows()
    assert [row.action for row in rows] == ["provider_account_promo_started", "provider_account_promo_completed"]
    for row in rows:
        assert row.target_id == f"antigravity:{ACCOUNT_KEY}"
        assert row.actor_username == OPERATOR_ACTOR
        assert set(_details(row)) == {"provider", "program", "outcome", "changed"}
        assert CAMPAIGN not in f"{row.details}"


@pytest.mark.asyncio
async def test_promo_surface_never_leaks_credentials_or_upstream_material(
    async_client: AsyncClient, install_probe, caplog
):
    caplog.set_level(logging.DEBUG)
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    started = await async_client.post(PROMO_START_URL)
    assert started.status_code == 200, started.text
    refused = await async_client.post(PROMO_COMPLETE_URL, json={})
    assert refused.status_code == 200, refused.text
    install_probe.set_error(
        AntigravityClientError(ANTIGRAVITY_TRANSPORT_ERROR_CODE, ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE)
    )
    failed = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True, "campaignReference": CAMPAIGN})
    assert failed.status_code == 200, failed.text
    assert failed.json()["outcome"] == "probe_failed"
    assert failed.json()["campaignReference"] is None
    assert await _promo_state() == "pending"

    install_probe.set_evidence(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
    completed = await async_client.post(PROMO_COMPLETE_URL, json={"confirmed": True})
    assert completed.status_code == 200, completed.text
    assert completed.json()["outcome"] == "activated"

    bodies = "\n".join([onboarded.text, started.text, refused.text, failed.text, completed.text])
    for body in (started, refused, failed, completed):
        assert set(body.json()) == RESPONSE_FIELDS
    rows = await _audit_rows()
    assert rows

    account = await _stored_account()
    ciphertexts = [
        column.decode("ascii")
        for column in (account.access_token_encrypted, account.refresh_token_encrypted, account.id_token_encrypted)
        if column is not None
    ]
    for token in PLAINTEXT_TOKENS:
        assert token not in bodies
        assert token not in caplog.text
        for row in rows:
            assert token not in f"{row.target_id} {row.details}"
    for ciphertext in ciphertexts:
        assert ciphertext not in bodies
        assert ciphertext not in caplog.text
    assert "projectId" not in bodies and "tierId" not in bodies and "verdict" not in bodies
    assert bodies.count(PLANS_URL) == 1
