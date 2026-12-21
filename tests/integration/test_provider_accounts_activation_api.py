"""Route-level coverage for the proof-gated Antigravity activation surface.

Every test drives the real `/api/provider-accounts/antigravity/activation`
route over the shared test application with the real database and the real
`AntigravityAccountActivationService`: the eligibility probe and the
single-shot onboarding seams are injected through the router's dependency
overrides, so no test reaches the network. Focus: a probe-proven account
activates exactly its own program; an already-activated record answers
idempotently without a probe call; a missing account answers the safe 404
envelope; ineligible, unknown, pending and probe-failed outcomes stay typed
refusals that are never rewritten into success; a move the declared graph
refuses answers the safe 409 envelope; concurrent calls are single-flight
over the route; the route requires admin and write access; and each
completed request audits exactly one identity-plus-outcome event with no
response, log or audit row carrying credential, project-id, tier or verdict
material.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from typing import Any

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
from app.modules.account_providers.api import (
    get_antigravity_activation_onboard,
    get_antigravity_activation_probe,
)
from app.modules.account_providers.descriptors import ActivationProgram, ProviderKey
from app.modules.account_providers.repository import ProviderAccountCredentials
from app.modules.account_providers.states import ProviderActivationState

pytestmark = pytest.mark.integration

ACCOUNT_KEY = "acct-antigravity-activation"
SUBJECT = "sub-antigravity-activation"
ACCESS_TOKEN = "activation-access-secret"
REFRESH_TOKEN = "activation-refresh-secret"
ID_TOKEN = "activation-id-secret"
PLAINTEXT_TOKENS = (ACCESS_TOKEN, REFRESH_TOKEN, ID_TOKEN)
OPERATOR_ACTOR = "ops-lead-activation"
PROVEN_PROJECT = "proj-activation-1"
CATALOG = ("gemini-3-pro", "gemini-3-flash")
ACTIVATION_URL = f"/api/provider-accounts/antigravity/activation/{ACCOUNT_KEY}"
ONBOARD_URL = "/api/provider-accounts/onboard"
ACTIVATION_AUDIT_ACTION = "provider_account_activated"
RESPONSE_FIELDS = {"outcome", "changed", "denialReason", "catalogModelCount"}
AUDIT_FIELDS = {"provider", "program", "outcome", "changed"}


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
    project: str | None = None,
    tier: str | None = None,
    catalog: tuple[str, ...] = (),
) -> AntigravityActivationEvidence:
    return AntigravityActivationEvidence(
        verdict=verdict,
        denial_reason=denial_reason,
        project_id=project,
        tier_id=tier,
        catalog_model_ids=catalog,
    )


def _confirmed(catalog: tuple[str, ...] = CATALOG, project: str = PROVEN_PROJECT) -> AntigravityActivationEvidence:
    return _evidence(
        AntigravityEligibilityVerdict.CONFIRMED,
        project=project,
        tier="tier-pro",
        catalog=catalog,
    )


def _missing_project(tier: str = "tier-pro") -> AntigravityActivationEvidence:
    return _evidence(AntigravityEligibilityVerdict.MISSING_PROJECT, tier=tier)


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
        self._queue: list[AntigravityActivationEvidence] = []
        self.gate: asyncio.Event | None = None
        self.calls: list[tuple[ProviderAccountCredentials, AntigravityActivationProbeOptions]] = []

    def set_evidence(self, evidence: AntigravityActivationEvidence) -> None:
        self._evidence = evidence
        self._queue.clear()
        self._error = None

    def set_evidence_queue(self, *evidences: AntigravityActivationEvidence) -> None:
        self._queue = list(evidences)
        self._evidence = None
        self._error = None

    def set_error(self, error: BaseException) -> None:
        self._error = error
        self._queue.clear()
        self._evidence = None

    async def __call__(
        self, credentials: ProviderAccountCredentials, options: AntigravityActivationProbeOptions
    ) -> AntigravityActivationEvidence:
        self.calls.append((credentials, options))
        if self.gate is not None:
            await self.gate.wait()
        if self._error is not None:
            raise self._error
        if self._queue:
            return self._queue.pop(0)
        assert self._evidence is not None, "unexpected probe call"
        return self._evidence


class _RecordingOnboard:
    """Injected onboarding double that records every call it receives."""

    def __init__(self, project: str = PROVEN_PROJECT) -> None:
        self._project = project
        self.calls: list[tuple[ProviderAccountCredentials, str, AntigravityActivationProbeOptions]] = []

    async def __call__(
        self, credentials: ProviderAccountCredentials, tier_id: str, options: AntigravityActivationProbeOptions
    ) -> str:
        self.calls.append((credentials, tier_id, options))
        return self._project


@pytest.fixture
def probe() -> _RecordingProbe:
    return _RecordingProbe()


@pytest.fixture
def onboard() -> _RecordingOnboard:
    return _RecordingOnboard()


@pytest.fixture
def install_seams(
    app_instance: FastAPI, probe: _RecordingProbe, onboard: _RecordingOnboard
) -> Iterator[_RecordingProbe]:
    app_instance.dependency_overrides[get_antigravity_activation_probe] = lambda: probe
    app_instance.dependency_overrides[get_antigravity_activation_onboard] = lambda: onboard
    yield probe
    app_instance.dependency_overrides.pop(get_antigravity_activation_probe, None)
    app_instance.dependency_overrides.pop(get_antigravity_activation_onboard, None)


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
        result = await session.execute(select(ProviderActivation).order_by(ProviderActivation.program))
        return list(result.scalars().all())


async def _activation_state() -> str:
    async with SessionLocal() as session:
        activations = ProviderActivationRepository(session)
        state = await activations.get(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION
        )
        assert isinstance(state, ProviderActivationState)
        return state.value


async def _set_activation_state(state: ProviderActivationState) -> None:
    async with SessionLocal() as session:
        activations = ProviderActivationRepository(session)
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION, state
        )


async def _audit_rows() -> list[AuditLog]:
    """Every activation audit row, in write order; other actions stay filtered out."""

    assert await drain_audit_log_tasks(5.0)
    async with SessionLocal() as session:
        result = await session.execute(
            select(AuditLog).where(AuditLog.action == ACTIVATION_AUDIT_ACTION).order_by(AuditLog.id)
        )
        return list(result.scalars().all())


def _details(row: AuditLog) -> dict[str, Any]:
    assert row.details is not None
    return json.loads(row.details)


@pytest.mark.asyncio
async def test_activation_succeeds_on_proven_evidence_and_writes_only_the_activation_program(
    async_client: AsyncClient, install_seams, onboard: _RecordingOnboard
):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    assert await _activation_rows() == []

    install_seams.set_evidence(_confirmed())
    activated = await async_client.post(ACTIVATION_URL)
    assert activated.status_code == 200, activated.text
    body = activated.json()
    assert body == {
        "outcome": "activated",
        "changed": True,
        "denialReason": None,
        "catalogModelCount": len(CATALOG),
    }
    assert set(body) == RESPONSE_FIELDS
    assert "projectId" not in activated.text and "tierId" not in activated.text
    assert "verdict" not in activated.text
    for token in PLAINTEXT_TOKENS:
        assert token not in activated.text

    assert await _activation_state() == "activated"
    rows = await _activation_rows()
    assert [(row.program, row.state) for row in rows] == [("antigravity_account_activation", "activated")]

    account = await _stored_account()
    assert account.state == "active"
    assert account.provider_project_id == PROVEN_PROJECT
    encryptor = TokenEncryptor()
    assert encryptor.decrypt(account.access_token_encrypted) == ACCESS_TOKEN
    assert account.refresh_token_encrypted is not None
    assert encryptor.decrypt(account.refresh_token_encrypted) == REFRESH_TOKEN

    assert len(install_seams.calls) == 1
    credentials, options = install_seams.calls[0]
    assert credentials.access_token == ACCESS_TOKEN
    assert isinstance(options, AntigravityActivationProbeOptions)
    assert options.project_hint is None
    assert onboard.calls == []

    audit_rows = await _audit_rows()
    assert [row.action for row in audit_rows] == [ACTIVATION_AUDIT_ACTION]
    assert audit_rows[0].target_type == "provider_account"
    assert audit_rows[0].target_id == f"antigravity:{ACCOUNT_KEY}"
    assert _details(audit_rows[0]) == {
        "provider": "antigravity",
        "program": "antigravity_account_activation",
        "outcome": "activated",
        "changed": True,
    }


@pytest.mark.asyncio
async def test_repeat_activation_is_idempotent_without_a_probe_call(async_client: AsyncClient, install_seams):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    install_seams.set_evidence(_confirmed())
    first = await async_client.post(ACTIVATION_URL)
    assert first.status_code == 200, first.text
    assert first.json()["outcome"] == "activated"

    repeat = await async_client.post(ACTIVATION_URL)
    assert repeat.status_code == 200, repeat.text
    assert repeat.json() == {
        "outcome": "already_activated",
        "changed": False,
        "denialReason": None,
        "catalogModelCount": 0,
    }
    assert len(install_seams.calls) == 1, "the repeat must answer from the store without a probe"
    assert len(await _activation_rows()) == 1

    rows = await _audit_rows()
    assert [_details(row)["outcome"] for row in rows] == ["activated", "already_activated"]
    assert [_details(row)["changed"] for row in rows] == [True, False]


@pytest.mark.asyncio
async def test_missing_account_answers_not_found_without_writes_or_audit(async_client: AsyncClient, install_seams):
    missing = await async_client.post(ACTIVATION_URL)
    assert missing.status_code == 404, missing.text
    assert missing.json()["error"]["code"] == "provider_account_not_found"
    assert await _audit_rows() == []
    assert await _activation_rows() == []
    assert install_seams.calls == []


@pytest.mark.asyncio
async def test_ineligible_unknown_and_failed_probes_stay_typed_refusals_without_writes(
    async_client: AsyncClient, install_seams
):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text

    install_seams.set_evidence(_evidence(AntigravityEligibilityVerdict.INELIGIBLE, denial_reason="VALIDATION_REQUIRED"))
    ineligible = await async_client.post(ACTIVATION_URL)
    assert ineligible.status_code == 200, ineligible.text
    assert ineligible.json() == {
        "outcome": "eligibility_refused",
        "changed": False,
        "denialReason": "VALIDATION_REQUIRED",
        "catalogModelCount": 0,
    }

    install_seams.set_evidence(_evidence(AntigravityEligibilityVerdict.UNKNOWN))
    unknown = await async_client.post(ACTIVATION_URL)
    assert unknown.status_code == 200, unknown.text
    assert unknown.json()["outcome"] == "eligibility_refused"
    assert unknown.json()["denialReason"] is None

    install_seams.set_error(
        AntigravityClientError(ANTIGRAVITY_TRANSPORT_ERROR_CODE, ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE)
    )
    failed = await async_client.post(ACTIVATION_URL)
    assert failed.status_code == 200, failed.text
    assert failed.json() == {
        "outcome": "probe_failed",
        "changed": False,
        "denialReason": None,
        "catalogModelCount": 0,
    }

    assert await _activation_state() == "not_activated"
    assert await _activation_rows() == []
    assert len(install_seams.calls) == 3
    rows = await _audit_rows()
    assert [_details(row)["outcome"] for row in rows] == [
        "eligibility_refused",
        "eligibility_refused",
        "probe_failed",
    ]
    assert all(_details(row)["changed"] is False for row in rows)


@pytest.mark.asyncio
async def test_pending_record_reconciles_probe_first_without_a_second_onboard(
    async_client: AsyncClient, install_seams, onboard: _RecordingOnboard
):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    await _set_activation_state(ProviderActivationState.PENDING)

    install_seams.set_evidence(_missing_project())
    still = await async_client.post(ACTIVATION_URL)
    assert still.status_code == 200, still.text
    assert still.json() == {
        "outcome": "pending",
        "changed": False,
        "denialReason": None,
        "catalogModelCount": 0,
    }
    assert await _activation_state() == "pending"
    assert onboard.calls == [], "a pending record reconciles probe-first and never re-POSTs"

    install_seams.set_evidence(_confirmed())
    activated = await async_client.post(ACTIVATION_URL)
    assert activated.status_code == 200, activated.text
    assert activated.json()["outcome"] == "activated"
    assert activated.json()["changed"] is True
    assert await _activation_state() == "activated"
    assert onboard.calls == []

    rows = await _audit_rows()
    assert [_details(row)["outcome"] for row in rows] == ["pending", "activated"]


@pytest.mark.asyncio
async def test_missing_project_onboards_once_and_verifies_before_activation(
    async_client: AsyncClient, install_seams, onboard: _RecordingOnboard
):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text

    install_seams.set_evidence_queue(_missing_project(), _confirmed())
    activated = await async_client.post(ACTIVATION_URL)
    assert activated.status_code == 200, activated.text
    body = activated.json()
    assert body["outcome"] == "activated"
    assert body["changed"] is True
    assert body["catalogModelCount"] == len(CATALOG)

    assert len(onboard.calls) == 1
    credentials, tier_id, options = onboard.calls[0]
    assert credentials.access_token == ACCESS_TOKEN
    assert tier_id == "tier-pro"
    assert isinstance(options, AntigravityActivationProbeOptions)
    assert len(install_seams.calls) == 2
    assert install_seams.calls[1][1].project_hint == PROVEN_PROJECT

    assert await _activation_state() == "activated"
    account = await _stored_account()
    assert account.provider_project_id == PROVEN_PROJECT
    rows = await _audit_rows()
    assert [_details(row)["outcome"] for row in rows] == ["activated"]


@pytest.mark.asyncio
async def test_graph_refused_activation_answers_the_safe_conflict_envelope(async_client: AsyncClient, install_seams):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    install_seams.set_evidence(_confirmed())
    activated = await async_client.post(ACTIVATION_URL)
    assert activated.status_code == 200, activated.text
    assert activated.json()["outcome"] == "activated"

    await _set_activation_state(ProviderActivationState.REVOKED)
    install_seams.set_evidence(_confirmed())
    refused = await async_client.post(ACTIVATION_URL)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "activation_graph_refused"
    assert await _activation_state() == "revoked"
    assert len(install_seams.calls) == 2
    for token in PLAINTEXT_TOKENS:
        assert token not in refused.text

    rows = await _audit_rows()
    assert [_details(row)["outcome"] for row in rows] == ["activated", "activation_graph_refused"]
    assert _details(rows[1])["changed"] is False


@pytest.mark.asyncio
async def test_concurrent_activation_is_single_flight_over_the_route(async_client: AsyncClient, install_seams):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    install_seams.set_evidence(_confirmed())
    install_seams.gate = asyncio.Event()

    async def _release() -> None:
        await asyncio.sleep(0.05)
        assert install_seams.gate is not None
        install_seams.gate.set()

    first, second, _ = await asyncio.gather(
        async_client.post(ACTIVATION_URL),
        async_client.post(ACTIVATION_URL),
        _release(),
    )
    install_seams.gate = None

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert sorted([first.json()["outcome"], second.json()["outcome"]]) == ["activated", "already_activated"]
    assert sorted([first.json()["changed"], second.json()["changed"]]) == [False, True]
    assert len(install_seams.calls) == 1, "only the single-flight leader may probe"
    rows = await _activation_rows()
    assert [(row.program, row.state) for row in rows] == [("antigravity_account_activation", "activated")]

    audit_rows = await _audit_rows()
    assert sorted(_details(row)["outcome"] for row in audit_rows) == ["activated", "already_activated"]


@pytest.mark.asyncio
async def test_activation_route_requires_admin_and_write_access(
    async_client: AsyncClient, app_instance: FastAPI, install_seams
):
    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text

    app_instance.dependency_overrides[require_dashboard_admin_access] = _deny_admin()
    try:
        denied = await async_client.post(ACTIVATION_URL)
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)
    assert denied.status_code == 403, denied.text
    assert denied.json()["error"]["code"] == "permission_denied"

    app_instance.dependency_overrides[require_dashboard_write_access] = _deny_write()
    try:
        read_only = await async_client.post(ACTIVATION_URL)
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_write_access, None)
    assert read_only.status_code == 403, read_only.text
    assert read_only.json()["error"]["code"] == "read_only_access"

    assert await _activation_state() == "not_activated"
    assert await _activation_rows() == []
    assert await _audit_rows() == []
    assert install_seams.calls == []


@pytest.mark.asyncio
async def test_audit_carries_principal_identity_and_outcome_only(
    async_client: AsyncClient, app_instance: FastAPI, install_seams
):
    app_instance.dependency_overrides[require_dashboard_admin_access] = _principal_as(OPERATOR_ACTOR)
    try:
        onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
        assert onboarded.status_code == 200, onboarded.text
        install_seams.set_evidence(_confirmed())
        activated = await async_client.post(ACTIVATION_URL)
        assert activated.status_code == 200, activated.text
        assert activated.json()["outcome"] == "activated"
    finally:
        app_instance.dependency_overrides.pop(require_dashboard_admin_access, None)

    rows = await _audit_rows()
    assert [row.action for row in rows] == [ACTIVATION_AUDIT_ACTION]
    row = rows[0]
    assert row.target_id == f"antigravity:{ACCOUNT_KEY}"
    assert row.actor_username == OPERATOR_ACTOR
    assert set(_details(row)) == AUDIT_FIELDS
    assert _details(row)["outcome"] == "activated"
    assert _details(row)["changed"] is True


@pytest.mark.asyncio
async def test_activation_surface_never_leaks_credentials_or_upstream_material(
    async_client: AsyncClient, install_seams, caplog
):
    caplog.set_level(logging.DEBUG)
    missing = await async_client.post(ACTIVATION_URL)
    assert missing.status_code == 404, missing.text

    onboarded = await async_client.post(ONBOARD_URL, json=_onboard_payload())
    assert onboarded.status_code == 200, onboarded.text
    await _set_activation_state(ProviderActivationState.PENDING)

    install_seams.set_evidence(_evidence(AntigravityEligibilityVerdict.INELIGIBLE, denial_reason="VALIDATION_REQUIRED"))
    ineligible = await async_client.post(ACTIVATION_URL)
    assert ineligible.status_code == 200, ineligible.text
    install_seams.set_error(
        AntigravityClientError(ANTIGRAVITY_TRANSPORT_ERROR_CODE, ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE)
    )
    failed = await async_client.post(ACTIVATION_URL)
    assert failed.status_code == 200, failed.text
    install_seams.set_evidence(_missing_project())
    pending = await async_client.post(ACTIVATION_URL)
    assert pending.status_code == 200, pending.text
    install_seams.set_evidence(_confirmed())
    activated = await async_client.post(ACTIVATION_URL)
    assert activated.status_code == 200, activated.text
    assert activated.json()["outcome"] == "activated"

    bodies = "\n".join([missing.text, ineligible.text, failed.text, pending.text, activated.text])
    for body in (ineligible, failed, pending, activated):
        assert set(body.json()) == RESPONSE_FIELDS
    rows = await _audit_rows()
    assert len(rows) == 4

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
    assert PROVEN_PROJECT not in bodies
    assert "projectId" not in bodies and "tierId" not in bodies and "verdict" not in bodies
    for row in rows:
        assert set(_details(row)) == AUDIT_FIELDS
