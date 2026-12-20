"""Proof-gated Antigravity account activation over the isolated store.

Unit tests run on a throwaway in-memory SQLite database built through
``Base.metadata.create_all`` with ``PRAGMA foreign_keys=ON`` (the same harness
as the activation-repository tests) against fake probe and onboarding seams;
the end-to-end tests drive the real client code against a scripted fake
upstream session on a throwaway file database, so no test reaches the
network. Focus: a registered account activates only the separate
``antigravity_account_activation`` program; the ``onboardUser`` mutation fires
at most once per durable record -- behind a ``pending`` write, reconciled
probe-first afterwards; the promo axis, the lifecycle axis and Gemini stay
untouched; a fresher reimport supersedes the metadata stamp; and results,
errors and logs carry no credential material.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.modules.account_providers.antigravity_activation as antigravity_activation_module
from app.core.clients import antigravity as antigravity_client_module
from app.core.clients.antigravity import (
    ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE,
    ONBOARD_TIMEOUT_CODE,
    AntigravityClientError,
    AntigravityEligibilityVerdict,
    AntigravityInvalidGrantError,
    AntigravityTOSViolationError,
)
from app.core.crypto import TokenEncryptor
from app.core.utils.time import utcnow
from app.db.models import Base, ProviderActivation
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.activations import ProviderActivationRepository
from app.modules.account_providers.antigravity_activation import (
    ACTIVATION_PROGRAM,
    AntigravityAccountActivationService,
    AntigravityActivationEvidence,
    AntigravityActivationOutcome,
    AntigravityActivationProbe,
    AntigravityActivationProbeOptions,
)
from app.modules.account_providers.descriptors import ActivationProgram, ProviderKey
from app.modules.account_providers.errors import UnsupportedActivationProgramError
from app.modules.account_providers.registry import DEFAULT_REGISTRY
from app.modules.account_providers.repository import (
    ProviderAccountCredentials,
    ProviderAccountRepository,
)
from app.modules.account_providers.states import ProviderAccountState, ProviderActivationState

pytestmark = pytest.mark.unit

ACCOUNT_KEY = "acct-google-1"
ACCESS_TOKEN = "at-antigravity-store-1"
REFRESH_TOKEN = "rt-antigravity-store-1"
PROJECT_ID = "proj-antigravity-store-1"
CATALOG = ("gemini-3-flash", "gemini-3-pro")
DIRECT_EGRESS = AntigravityActivationProbeOptions(
    allow_direct_egress=True,
    onboard_poll_interval_seconds=0,
    onboard_operation_timeout_seconds=0.05,
)


@pytest.fixture
async def session_factory() -> AsyncIterator[Callable[[], AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")

    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record) -> None:  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, expire_on_commit=False)

    def get_session() -> AsyncSession:
        return maker()

    yield get_session

    await engine.dispose()


@pytest.fixture
def encryptor() -> TokenEncryptor:
    return TokenEncryptor(key=Fernet.generate_key())


def _evidence(
    verdict: AntigravityEligibilityVerdict,
    *,
    denial_reason: str | None = None,
    project_id: str | None = PROJECT_ID,
    catalog: tuple[str, ...] = CATALOG,
) -> AntigravityActivationEvidence:
    """The evidence a probe would return for the given verdict."""

    confirmed = verdict is AntigravityEligibilityVerdict.CONFIRMED
    # CONFIRMED and MISSING_PROJECT both carry explicit tier evidence (that is
    # what separates them from UNKNOWN), but only CONFIRMED carries a project.
    has_tier = confirmed or verdict is AntigravityEligibilityVerdict.MISSING_PROJECT
    return AntigravityActivationEvidence(
        verdict=verdict,
        denial_reason=denial_reason,
        project_id=project_id if confirmed else None,
        tier_id="tier-pro" if has_tier else None,
        catalog_model_ids=catalog if confirmed else (),
    )


class _RecordingProbe:
    """Probe double that records the credentials it was handed."""

    def __init__(
        self,
        evidence: AntigravityActivationEvidence | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self._evidence = evidence
        self._error = error
        self.calls: list[tuple[ProviderAccountCredentials, AntigravityActivationProbeOptions]] = []

    async def __call__(
        self, credentials: ProviderAccountCredentials, options: AntigravityActivationProbeOptions
    ) -> AntigravityActivationEvidence:
        self.calls.append((credentials, options))
        if self._error is not None:
            raise self._error
        assert self._evidence is not None, "unexpected probe call"
        return self._evidence


class _ScriptedProbe:
    """Probe double returning a scripted evidence sequence."""

    def __init__(self, *evidence: AntigravityActivationEvidence, error: BaseException | None = None) -> None:
        self._script = list(evidence)
        self._error = error
        self.options: list[AntigravityActivationProbeOptions] = []

    async def __call__(
        self, credentials: ProviderAccountCredentials, options: AntigravityActivationProbeOptions
    ) -> AntigravityActivationEvidence:
        self.options.append(options)
        if self._script:
            return self._script.pop(0)
        if self._error is not None:
            # The script is exhausted: the next probe call fails, which is
            # how a verify-probe failure after a successful call is scripted.
            raise self._error
        raise AssertionError("unexpected probe call")


class _RecordingOnboard:
    """Onboarding double returning a project and recording the request."""

    def __init__(
        self,
        project: str = PROJECT_ID,
        *,
        error: AntigravityClientError | None = None,
    ) -> None:
        self._project = project
        self._error = error
        self.calls: list[tuple[ProviderAccountCredentials, str, AntigravityActivationProbeOptions]] = []

    async def __call__(
        self, credentials: ProviderAccountCredentials, tier_id: str, options: AntigravityActivationProbeOptions
    ) -> str:
        self.calls.append((credentials, tier_id, options))
        if self._error is not None:
            raise self._error
        return self._project


def _service(
    session: AsyncSession,
    encryptor: TokenEncryptor,
    probe: AntigravityActivationProbe,
    onboard: Any | None = None,
) -> AntigravityAccountActivationService:
    kwargs: dict[str, Any] = {"probe": probe}
    if onboard is not None:
        kwargs["onboard"] = onboard
    return AntigravityAccountActivationService(
        ProviderAccountRepository(session, encryptor),
        ProviderActivationRepository(session),
        **kwargs,
    )


async def _store_antigravity_account(
    session: AsyncSession,
    encryptor: TokenEncryptor,
    account_key: str = ACCOUNT_KEY,
    state: ProviderAccountState = ProviderAccountState.ACTIVE,
) -> ProviderAccountRepository:
    accounts = ProviderAccountRepository(session, encryptor)
    await accounts.upsert(
        ProviderAccountSnapshot(
            provider=DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY), account_key=account_key, state=state
        ),
        access_token=ACCESS_TOKEN,
        refresh_token=REFRESH_TOKEN,
    )
    return accounts


async def _activation_rows(session: AsyncSession) -> list[ProviderActivation]:
    rows = (
        (await session.execute(select(ProviderActivation).order_by(ProviderActivation.program.asc()))).scalars().all()
    )
    return list(rows)


# -- the proven path -----------------------------------------------------------


async def test_registered_account_activates_only_the_account_activation_program(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.ACTIVATED
        assert result.changed is True
        assert result.verdict is AntigravityEligibilityVerdict.CONFIRMED
        assert result.project_id == PROJECT_ID
        assert result.tier_id == "tier-pro"
        assert result.catalog_model_count == len(CATALOG)

        # Exactly one activation row exists, and it is the account activation
        # program -- the promo has no row at all.
        rows = await _activation_rows(session)
        assert [(row.provider_key, row.account_key, row.program) for row in rows] == [
            (ProviderKey.ANTIGRAVITY.value, ACCOUNT_KEY, ACTIVATION_PROGRAM.value)
        ]
        activations = ProviderActivationRepository(session)
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ActivationProgram.ANTIGRAVITY_PROMO)
            is ProviderActivationState.NOT_ACTIVATED
        )

        # The proven project is stamped on the account row, while the
        # lifecycle axis and the stored credentials stay exactly as they
        # were: activation never re-imports or re-encrypts the account.
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.state == ProviderAccountState.ACTIVE.value
        assert row.provider_project_id == PROJECT_ID
        credentials = accounts.decrypt_credentials(row)
        assert credentials.access_token == ACCESS_TOKEN
        assert credentials.refresh_token == REFRESH_TOKEN

        # The probe received the stored credentials and the default options.
        assert len(probe.calls) == 1
        handed_credentials, handed_options = probe.calls[0]
        assert handed_credentials.access_token == ACCESS_TOKEN
        assert handed_credentials.refresh_token == REFRESH_TOKEN
        assert handed_options == AntigravityActivationProbeOptions()


async def test_repeat_activation_is_an_idempotent_fast_path_without_a_probe(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)
        assert (await service.activate(ACCOUNT_KEY)).outcome is AntigravityActivationOutcome.ACTIVATED
        assert len(probe.calls) == 1

        # A broken probe proves the fast path never re-probes.
        failing = _RecordingProbe(error=AntigravityClientError("transport_error", ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE))
        repeat = _service(session, encryptor, failing)

        result = await repeat.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.ALREADY_ACTIVATED
        assert result.changed is False
        assert failing.calls == []
        assert len(await _activation_rows(session)) == 1


async def test_activation_never_touches_promo_lifecycle_or_gemini(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        await accounts.upsert(
            ProviderAccountSnapshot(
                provider=DEFAULT_REGISTRY.get(ProviderKey.GEMINI),
                account_key=ACCOUNT_KEY,
                state=ProviderAccountState.ACTIVE,
            ),
            access_token="at-gemini-1",
            refresh_token="rt-gemini-1",
        )
        activations = ProviderActivationRepository(session)
        # A pre-existing promo record proves the service leaves it alone.
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ActivationProgram.ANTIGRAVITY_PROMO, ProviderActivationState.ACTIVATED
        )
        service = _service(session, encryptor, _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED)))

        assert (await service.activate(ACCOUNT_KEY)).outcome is AntigravityActivationOutcome.ACTIVATED

        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION.value, ProviderActivationState.ACTIVATED.value),
            (ActivationProgram.ANTIGRAVITY_PROMO.value, ProviderActivationState.ACTIVATED.value),
        ]
        # Gemini declares no activation programs: the same Google account key
        # on Gemini has no activation axis at all.
        with pytest.raises(UnsupportedActivationProgramError):
            await activations.get(ProviderKey.GEMINI, ACCOUNT_KEY, ACTIVATION_PROGRAM)
        gemini_row = await accounts.get(ProviderKey.GEMINI, ACCOUNT_KEY)
        antigravity_row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert gemini_row is not None and antigravity_row is not None
        assert gemini_row.state == ProviderAccountState.ACTIVE.value
        assert antigravity_row.state == ProviderAccountState.ACTIVE.value


# -- the refusals: no probe, no write -----------------------------------------


async def test_missing_account_does_not_activate(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        result = await service.activate("absent-account")

        assert result.outcome is AntigravityActivationOutcome.ACCOUNT_MISSING
        assert result.changed is False
        assert probe.calls == []
        assert await _activation_rows(session) == []


async def test_already_activated_is_reported_before_any_probe(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        activations = ProviderActivationRepository(session)
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM, ProviderActivationState.ACTIVATED
        )
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.ALREADY_ACTIVATED
        assert result.changed is False
        assert probe.calls == []
        assert len(await _activation_rows(session)) == 1


@pytest.mark.parametrize(
    ("verdict", "denial_reason"),
    [
        (AntigravityEligibilityVerdict.INELIGIBLE, None),
        (AntigravityEligibilityVerdict.INELIGIBLE, "VALIDATION_REQUIRED"),
        (AntigravityEligibilityVerdict.INELIGIBLE, "INELIGIBLE_ACCOUNT"),
        (AntigravityEligibilityVerdict.UNKNOWN, None),
    ],
)
async def test_unproven_verdicts_never_activate(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    verdict: AntigravityEligibilityVerdict,
    denial_reason: str | None,
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        service = _service(session, encryptor, _RecordingProbe(_evidence(verdict, denial_reason=denial_reason)))

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.ELIGIBILITY_REFUSED
        assert result.changed is False
        assert result.verdict is verdict
        assert result.denial_reason == denial_reason
        assert result.catalog_model_count == 0
        assert await _activation_rows(session) == []
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.state == ProviderAccountState.ACTIVE.value


async def test_empty_catalog_refuses_activation(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        service = _service(
            session,
            encryptor,
            _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED, catalog=())),
        )

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.CATALOG_REFUSED
        assert result.changed is False
        assert result.verdict is AntigravityEligibilityVerdict.CONFIRMED
        assert result.catalog_model_count == 0
        assert await _activation_rows(session) == []


async def test_probe_failure_refuses_activation_without_a_write(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        service = _service(
            session,
            encryptor,
            _RecordingProbe(error=AntigravityClientError("transport_error", ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE)),
        )

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.PROBE_FAILED
        assert result.changed is False
        assert result.verdict is None
        assert result.denial_reason is None
        assert result.project_id is None
        assert await _activation_rows(session) == []


async def test_revoked_record_refuses_the_move_and_stays_revoked(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        activations = ProviderActivationRepository(session)
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM, ProviderActivationState.ACTIVATED
        )
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM, ProviderActivationState.REVOKED
        )
        service = _service(session, encryptor, _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED)))

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.ACTIVATION_GRAPH_REFUSED
        assert result.changed is False
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.REVOKED
        )
        # The refused move never even stamps metadata on the revoked record.
        row = await ProviderAccountRepository(session, encryptor).get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.provider_project_id is None


# -- credential safety ---------------------------------------------------------


async def test_results_and_outcomes_carry_no_credential_material(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        service = _service(session, encryptor, _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED)))

        activated = await service.activate(ACCOUNT_KEY)
        assert ACCESS_TOKEN not in repr(activated)
        assert REFRESH_TOKEN not in repr(activated)
        assert ACCESS_TOKEN not in str(activated.outcome.value)

        refused = await service.activate("absent-account")
        assert ACCESS_TOKEN not in repr(refused)
        assert REFRESH_TOKEN not in repr(refused)

        # The already-activated fast path returns before probing, so force
        # the probe-failure path on a fresh identity instead.
        await _store_antigravity_account(session, encryptor, account_key="acct-google-2")
        failed = _service(
            session,
            encryptor,
            _RecordingProbe(error=AntigravityClientError("transport_error", ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE)),
        )
        probe_failed = await failed.activate("acct-google-2")
        assert probe_failed.outcome is AntigravityActivationOutcome.PROBE_FAILED
        assert ACCESS_TOKEN not in repr(probe_failed)
        assert REFRESH_TOKEN not in repr(probe_failed)
        assert probe_failed.verdict is None and probe_failed.denial_reason is None


# -- the onboarding path: one POST behind a durable pending ---------------------


async def test_missing_project_starts_pending_onboarding_and_proves_before_activated(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        missing = _evidence(AntigravityEligibilityVerdict.MISSING_PROJECT)
        confirmed = _evidence(AntigravityEligibilityVerdict.CONFIRMED)
        probe = _ScriptedProbe(missing, confirmed)
        onboard = _RecordingOnboard()
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.ACTIVATED
        assert result.changed is True
        assert result.project_id == PROJECT_ID
        # Exactly one onboarding call, carrying the explicitly named tier.
        assert len(onboard.calls) == 1
        _, handed_tier, handed_options = onboard.calls[0]
        assert handed_tier == "tier-pro"
        assert handed_options == AntigravityActivationProbeOptions()
        # The verify probe re-proved against the provisioned project.
        assert probe.options[1].project_hint == PROJECT_ID
        activations = ProviderActivationRepository(session)
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.ACTIVATED
        )
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.provider_project_id == PROJECT_ID


async def test_pending_onboarded_record_reconciles_to_activated_without_a_second_onboard(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        activations = ProviderActivationRepository(session)
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM, ProviderActivationState.PENDING
        )
        probe = _ScriptedProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        onboard = _RecordingOnboard()
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.ACTIVATED
        assert result.changed is True
        assert onboard.calls == []
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.ACTIVATED
        )


async def test_onboard_timeout_stays_pending_and_reports_the_typed_code(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        probe = _ScriptedProbe(_evidence(AntigravityEligibilityVerdict.MISSING_PROJECT))
        onboard = _RecordingOnboard(
            error=AntigravityClientError(ONBOARD_TIMEOUT_CODE, "Antigravity onboarding did not complete in time")
        )
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.PENDING
        assert result.changed is True
        assert result.error_code == ONBOARD_TIMEOUT_CODE
        assert len(onboard.calls) == 1
        activations = ProviderActivationRepository(session)
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.PENDING
        )
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.provider_project_id is None


async def test_repeat_pending_call_reconciles_without_a_second_onboard(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        activations = ProviderActivationRepository(session)
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM, ProviderActivationState.PENDING
        )
        probe = _ScriptedProbe(_evidence(AntigravityEligibilityVerdict.MISSING_PROJECT))
        onboard = _RecordingOnboard()
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.PENDING
        assert result.changed is False
        assert result.verdict is AntigravityEligibilityVerdict.MISSING_PROJECT
        assert onboard.calls == []
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.PENDING
        )


async def test_unproven_verify_evidence_after_onboarding_stays_pending(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        # The onboarding returned a project, but the verify probe finds a
        # different project: the activation is not proven and stays pending.
        mismatched = AntigravityActivationEvidence(
            verdict=AntigravityEligibilityVerdict.CONFIRMED,
            denial_reason=None,
            project_id="proj-someone-else",
            tier_id="tier-pro",
            catalog_model_ids=CATALOG,
        )
        probe = _ScriptedProbe(
            _evidence(AntigravityEligibilityVerdict.MISSING_PROJECT),
            mismatched,
        )
        onboard = _RecordingOnboard()
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.PENDING
        assert result.changed is True
        assert result.project_id == "proj-someone-else"
        assert (
            await ProviderActivationRepository(session).get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.PENDING
        )


async def test_verify_catalog_refuses_and_stays_pending(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _ScriptedProbe(
            _evidence(AntigravityEligibilityVerdict.MISSING_PROJECT),
            _evidence(AntigravityEligibilityVerdict.CONFIRMED, catalog=()),
        )
        onboard = _RecordingOnboard()
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.PENDING
        assert result.catalog_model_count == 0
        assert (
            await ProviderActivationRepository(session).get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.PENDING
        )


async def test_verify_probe_failure_stays_pending_without_a_second_onboard(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _ScriptedProbe(
            _evidence(AntigravityEligibilityVerdict.MISSING_PROJECT),
            error=AntigravityClientError("transport_error", ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE),
        )
        onboard = _RecordingOnboard()
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.PENDING
        assert result.error_code == "transport_error"
        assert len(onboard.calls) == 1
        assert (
            await ProviderActivationRepository(session).get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.PENDING
        )


@pytest.mark.parametrize(
    "error",
    [
        AntigravityInvalidGrantError("invalid_grant", "grant rejected"),
        AntigravityTOSViolationError("tos_violation", "suspended"),
        AntigravityClientError("PERMISSION_DENIED", "onboarding refused"),
        AntigravityClientError("http_403", "onboarding refused"),
    ],
)
async def test_definite_onboard_refusal_fails_the_record_through_the_graph(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    error: AntigravityClientError,
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        probe = _ScriptedProbe(_evidence(AntigravityEligibilityVerdict.MISSING_PROJECT))
        onboard = _RecordingOnboard(error=error)
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.ONBOARD_REFUSED
        assert result.changed is True
        assert result.error_code == error.code
        activations = ProviderActivationRepository(session)
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.FAILED
        )
        # A definite refusal never retries: the next call stays failed
        # without another POST.
        repeat = _service(
            session,
            encryptor,
            _ScriptedProbe(_evidence(AntigravityEligibilityVerdict.MISSING_PROJECT)),
            _RecordingOnboard(),
        )
        again = await repeat.activate(ACCOUNT_KEY)
        assert again.outcome is AntigravityActivationOutcome.ONBOARD_REFUSED
        assert again.changed is False
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.FAILED
        )
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.provider_project_id is None


async def test_transient_onboard_failure_stays_pending(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _ScriptedProbe(_evidence(AntigravityEligibilityVerdict.MISSING_PROJECT))
        onboard = _RecordingOnboard(
            error=AntigravityClientError("transport_error", ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE)
        )
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.PENDING
        assert result.error_code == "transport_error"
        assert (
            await ProviderActivationRepository(session).get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.PENDING
        )


async def test_onboard_of_a_completed_lro_without_project_stays_pending(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        # ``invalid_response`` covers a done LRO without a project: an
        # unusable answer is an ambiguous outcome, not an activation.
        probe = _ScriptedProbe(_evidence(AntigravityEligibilityVerdict.MISSING_PROJECT))
        onboard = _RecordingOnboard(error=AntigravityClientError("invalid_response", "missing project"))
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.PENDING
        assert result.error_code == "invalid_response"
        assert (
            await ProviderActivationRepository(session).get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.PENDING
        )


async def test_revoked_record_may_reattempt_onboarding_along_the_declared_graph(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        activations = ProviderActivationRepository(session)
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM, ProviderActivationState.ACTIVATED
        )
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM, ProviderActivationState.REVOKED
        )
        probe = _ScriptedProbe(
            _evidence(AntigravityEligibilityVerdict.MISSING_PROJECT),
            _evidence(AntigravityEligibilityVerdict.CONFIRMED),
        )
        onboard = _RecordingOnboard()
        service = _service(session, encryptor, probe, onboard)

        result = await service.activate(ACCOUNT_KEY)

        # The graph allows revoked -> pending, so a revoked record may legally
        # re-attempt onboarding once; the confirmed final move still runs the
        # proof chain and the metadata stamp.
        assert result.outcome is AntigravityActivationOutcome.ACTIVATED
        assert len(onboard.calls) == 1
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.ACTIVATED
        )
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.provider_project_id == PROJECT_ID


# -- stale reimport protection --------------------------------------------------


async def test_fresher_reimport_supersedes_the_metadata_stamp_and_activation(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        reimported_expiry = utcnow() + timedelta(hours=1)
        reimported_project = "proj-from-reimport"

        async def _reimport_during_probe(
            credentials: ProviderAccountCredentials, options: AntigravityActivationProbeOptions
        ) -> AntigravityActivationEvidence:
            # A concurrent reimport lands while the probes run: new
            # credentials, a new access expiry and its own project id.
            await accounts.upsert(
                ProviderAccountSnapshot(
                    provider=DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY),
                    account_key=ACCOUNT_KEY,
                    state=ProviderAccountState.ACTIVE,
                ),
                access_token="at-reimported",
                refresh_token="rt-reimported",
                access_expires_at=reimported_expiry,
                provider_project_id=reimported_project,
            )
            return _evidence(AntigravityEligibilityVerdict.CONFIRMED)

        service = _service(session, encryptor, _reimport_during_probe)

        result = await service.activate(ACCOUNT_KEY)

        assert result.outcome is AntigravityActivationOutcome.REIMPORT_SUPERSEDED
        assert result.changed is False
        activations = ProviderActivationRepository(session)
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.NOT_ACTIVATED
        )
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        # The reimport wins: its project and access expiry stay exactly as
        # reimported, and the stale attempt writes nothing.
        assert row.provider_project_id == reimported_project
        assert row.access_expires_at == reimported_expiry
        assert accounts.decrypt_credentials(row).access_token == "at-reimported"


# -- metadata preservation -------------------------------------------------------


async def test_activation_preserves_the_reimported_access_expiry(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = ProviderAccountRepository(session, encryptor)
        expires_at = utcnow() + timedelta(hours=2)
        await accounts.upsert(
            ProviderAccountSnapshot(
                provider=DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY),
                account_key=ACCOUNT_KEY,
                state=ProviderAccountState.ACTIVE,
            ),
            access_token=ACCESS_TOKEN,
            refresh_token=REFRESH_TOKEN,
            access_expires_at=expires_at,
        )
        service = _service(
            session,
            encryptor,
            _ScriptedProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED)),
        )

        assert (await service.activate(ACCOUNT_KEY)).outcome is AntigravityActivationOutcome.ACTIVATED

        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.provider_project_id == PROJECT_ID
        assert row.access_expires_at == expires_at


# -- single flight ---------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_single_flight_locks() -> Iterator[None]:
    antigravity_activation_module._SINGLE_FLIGHT_LOCKS.clear()
    yield
    antigravity_activation_module._SINGLE_FLIGHT_LOCKS.clear()


async def test_concurrent_activation_is_single_flight_per_account_program(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        release = asyncio.Event()

        async def _slow_probe(
            credentials: ProviderAccountCredentials, options: AntigravityActivationProbeOptions
        ) -> AntigravityActivationEvidence:
            await release.wait()
            return _evidence(AntigravityEligibilityVerdict.CONFIRMED)

        onboard = _RecordingOnboard()
        service = _service(session, encryptor, _slow_probe, onboard)

        first = asyncio.create_task(service.activate(ACCOUNT_KEY))
        await asyncio.sleep(0.05)
        second = asyncio.create_task(service.activate(ACCOUNT_KEY))
        await asyncio.sleep(0.05)
        # The first caller still holds the single-flight lock, so the second
        # one has not probed or onboarded anything yet.
        assert onboard.calls == []
        release.set()

        results = await asyncio.gather(first, second)

        assert [result.outcome for result in results] == [
            AntigravityActivationOutcome.ACTIVATED,
            AntigravityActivationOutcome.ALREADY_ACTIVATED,
        ]
        assert onboard.calls == []


async def test_single_flight_is_shared_across_service_instances(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        release = asyncio.Event()

        async def _slow_probe(
            credentials: ProviderAccountCredentials, options: AntigravityActivationProbeOptions
        ) -> AntigravityActivationEvidence:
            await release.wait()
            return _evidence(AntigravityEligibilityVerdict.CONFIRMED)

        onboard = _RecordingOnboard()
        # A second service instance for the same account must share the
        # process-local single-flight lock.
        first_service = _service(session, encryptor, _slow_probe, onboard)
        second_service = _service(session, encryptor, _slow_probe, onboard)

        first = asyncio.create_task(first_service.activate(ACCOUNT_KEY))
        await asyncio.sleep(0.05)
        second = asyncio.create_task(second_service.activate(ACCOUNT_KEY))
        await asyncio.sleep(0.05)
        assert onboard.calls == []
        release.set()

        results = await asyncio.gather(first, second)

        assert [result.outcome for result in results] == [
            AntigravityActivationOutcome.ACTIVATED,
            AntigravityActivationOutcome.ALREADY_ACTIVATED,
        ]
        assert onboard.calls == []


# -- end-to-end over the real client code and a scripted fake upstream ----------
# The tests below drive the service with its default probe and onboarding
# seams against a scripted aiohttp session (the same ``lease_http_session``
# idiom the client tests use), on a throwaway file database so two engines can
# observe the same durable rows. No test reaches the network.


def _load_missing_project() -> dict[str, Any]:
    return {"paidTier": {"id": "tier-pro"}}


def _load_confirmed() -> dict[str, Any]:
    return {"paidTier": {"id": "tier-pro"}, "cloudaicompanionProject": PROJECT_ID}


def _onboard_done() -> dict[str, Any]:
    return {"done": True, "response": {"cloudaicompanionProject": PROJECT_ID}}


def _onboard_pending() -> dict[str, Any]:
    return {"name": "operations/onboard-1"}


def _catalog_payload() -> dict[str, Any]:
    return {"models": {"gemini-3-flash": {}, "gemini-3-pro": {"modelId": "gemini-3-pro"}}}


class _ScriptedResponse:
    """Fake aiohttp JSON response with an optional async entry hook."""

    def __init__(
        self,
        *,
        status: int,
        data: Any,
        on_enter: Callable[[], Any] | None = None,
    ) -> None:
        self.status = status
        self._data = data
        self._on_enter = on_enter

    async def json(self, content_type: str | None = None) -> Any:
        del content_type
        return self._data

    async def text(self) -> str:
        return json.dumps(self._data)

    async def __aenter__(self) -> _ScriptedResponse:
        if self._on_enter is not None:
            await self._on_enter()
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        return False


class _ScriptedUpstream:
    """Fake aiohttp session scripting responses per URL suffix.

    Each request pops the next scripted response for the first suffix that
    matches the URL, so tests script exactly the calls they expect and any
    extra upstream request fails loudly instead of hitting the network.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._scripted: dict[str, list[_ScriptedResponse]] = {}

    def script(self, url_suffix: str, *responses: _ScriptedResponse) -> None:
        self._scripted.setdefault(url_suffix, []).extend(responses)

    def request(self, method: str, url: str, **kwargs: Any) -> _ScriptedResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        for suffix, responses in self._scripted.items():
            if url.endswith(suffix) and responses:
                return responses.pop(0)
        raise AssertionError(f"unexpected upstream request: {method} {url}")

    def post(self, url: str, **kwargs: Any) -> _ScriptedResponse:
        return self.request("POST", url, **kwargs)

    def posts(self, url_suffix: str) -> int:
        return sum(1 for call in self.calls if call["method"] == "POST" and call["url"].endswith(url_suffix))


class _UpstreamLease:
    """Lease double handing every client call the same scripted session."""

    def __init__(self, session: _ScriptedUpstream) -> None:
        self._session = session

    def __call__(self, _session: Any = None) -> _UpstreamLease:
        return self

    async def __aenter__(self) -> _ScriptedUpstream:
        return self._session

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> bool:
        del exc_type, exc, tb
        return False


@pytest.fixture
async def file_session_factory(tmp_path: Any) -> AsyncIterator[Callable[[], AsyncSession]]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'activation-onboarding.sqlite3'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, expire_on_commit=False)

    def get_session() -> AsyncSession:
        return maker()

    yield get_session

    await engine.dispose()


async def test_full_onboarding_flow_over_the_fake_upstream_activates_and_stamps_metadata(
    file_session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upstream = _ScriptedUpstream()
    upstream.script(":loadCodeAssist", _ScriptedResponse(status=200, data=_load_missing_project()))
    upstream.script(":onboardUser", _ScriptedResponse(status=200, data=_onboard_done()))
    upstream.script(":loadCodeAssist", _ScriptedResponse(status=200, data=_load_confirmed()))
    upstream.script(":fetchAvailableModels", _ScriptedResponse(status=200, data=_catalog_payload()))
    monkeypatch.setattr(antigravity_client_module, "lease_http_session", _UpstreamLease(upstream))

    async with file_session_factory() as session:
        accounts = ProviderAccountRepository(session, encryptor)
        expires_at = utcnow() + timedelta(hours=1)
        await accounts.upsert(
            ProviderAccountSnapshot(
                provider=DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY),
                account_key=ACCOUNT_KEY,
                state=ProviderAccountState.ACTIVE,
            ),
            access_token=ACCESS_TOKEN,
            refresh_token=REFRESH_TOKEN,
            access_expires_at=expires_at,
        )
        service = AntigravityAccountActivationService(
            accounts,
            ProviderActivationRepository(session),
        )

        result = await service.activate(ACCOUNT_KEY, options=DIRECT_EGRESS)

        assert result.outcome is AntigravityActivationOutcome.ACTIVATED
        assert result.changed is True
        assert result.project_id == PROJECT_ID
        assert result.verdict is AntigravityEligibilityVerdict.CONFIRMED
        assert result.catalog_model_count == 2
        # Exactly one onboarding POST for the whole flow.
        assert upstream.posts(":onboardUser") == 1
        # The verify probe re-ran loadCodeAssist against the provisioned
        # project before the activation moved on.
        load_calls = [call for call in upstream.calls if call["url"].endswith(":loadCodeAssist")]
        assert len(load_calls) == 2
        assert load_calls[1]["json"]["cloudaicompanionProject"] == PROJECT_ID
        activations = ProviderActivationRepository(session)
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.ACTIVATED
        )
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.provider_project_id == PROJECT_ID
        assert row.access_expires_at == expires_at
        assert row.state == ProviderAccountState.ACTIVE.value


async def test_concurrent_calls_over_the_fake_upstream_fire_exactly_one_onboard_post(
    tmp_path: Any,
    encryptor: TokenEncryptor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "activation-concurrent.sqlite3"
    engines = []
    makers = []
    for _ in range(2):
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        engines.append(engine)
        makers.append(async_sessionmaker(engine, expire_on_commit=False))

    upstream = _ScriptedUpstream()
    upstream.script(":loadCodeAssist", _ScriptedResponse(status=200, data=_load_missing_project()))
    onboard_seen = asyncio.Event()
    release = asyncio.Event()

    async def _hold_onboard_response() -> None:
        onboard_seen.set()
        await release.wait()

    upstream.script(
        ":onboardUser",
        _ScriptedResponse(status=200, data=_onboard_done(), on_enter=_hold_onboard_response),
    )
    upstream.script(":loadCodeAssist", _ScriptedResponse(status=200, data=_load_confirmed()))
    upstream.script(":fetchAvailableModels", _ScriptedResponse(status=200, data=_catalog_payload()))
    monkeypatch.setattr(antigravity_client_module, "lease_http_session", _UpstreamLease(upstream))

    try:
        async with makers[0]() as session_a, makers[1]() as session_b:
            accounts_a = ProviderAccountRepository(session_a, encryptor)
            await accounts_a.upsert(
                ProviderAccountSnapshot(
                    provider=DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY),
                    account_key=ACCOUNT_KEY,
                    state=ProviderAccountState.ACTIVE,
                ),
                access_token=ACCESS_TOKEN,
                refresh_token=REFRESH_TOKEN,
            )
            service_a = AntigravityAccountActivationService(
                accounts_a,
                ProviderActivationRepository(session_a),
            )
            service_b = AntigravityAccountActivationService(
                ProviderAccountRepository(session_b, encryptor),
                ProviderActivationRepository(session_b),
            )

            first = asyncio.create_task(service_a.activate(ACCOUNT_KEY, options=DIRECT_EGRESS))
            await onboard_seen.wait()
            # The first caller holds the single-flight lock while its
            # onboarding is in flight, so the concurrent caller cannot even
            # read the store yet.
            second = asyncio.create_task(service_b.activate(ACCOUNT_KEY, options=DIRECT_EGRESS))
            await asyncio.sleep(0.05)
            assert upstream.posts(":onboardUser") == 1
            release.set()

            results = await asyncio.gather(first, second)

        assert [result.outcome for result in results] == [
            AntigravityActivationOutcome.ACTIVATED,
            AntigravityActivationOutcome.ALREADY_ACTIVATED,
        ]
        assert upstream.posts(":onboardUser") == 1
        # The durable record and metadata settled exactly once.
        async with makers[0]() as session:
            row = await ProviderAccountRepository(session, encryptor).get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
            assert row is not None
            assert row.provider_project_id == PROJECT_ID
            assert (
                await ProviderActivationRepository(session).get(
                    ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM
                )
                is ProviderActivationState.ACTIVATED
            )
    finally:
        for engine in engines:
            await engine.dispose()


async def test_onboard_timeout_reconciles_to_activated_without_a_second_post(
    file_session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upstream = _ScriptedUpstream()
    upstream.script(":loadCodeAssist", _ScriptedResponse(status=200, data=_load_missing_project()))
    upstream.script(":onboardUser", _ScriptedResponse(status=200, data=_onboard_pending()))
    upstream.script(
        "operations/onboard-1",
        *[_ScriptedResponse(status=200, data=_onboard_pending()) for _ in range(30)],
    )
    monkeypatch.setattr(antigravity_client_module, "lease_http_session", _UpstreamLease(upstream))

    async with file_session_factory() as session:
        accounts = ProviderAccountRepository(session, encryptor)
        await accounts.upsert(
            ProviderAccountSnapshot(
                provider=DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY),
                account_key=ACCOUNT_KEY,
                state=ProviderAccountState.ACTIVE,
            ),
            access_token=ACCESS_TOKEN,
            refresh_token=REFRESH_TOKEN,
        )
        activations = ProviderActivationRepository(session)
        service = AntigravityAccountActivationService(accounts, activations)

        timed_out = await service.activate(ACCOUNT_KEY, options=DIRECT_EGRESS)

        assert timed_out.outcome is AntigravityActivationOutcome.PENDING
        assert timed_out.changed is True
        assert timed_out.error_code == ONBOARD_TIMEOUT_CODE
        assert upstream.posts(":onboardUser") == 1
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.PENDING
        )

        # The LRO completed upstream after the timeout: the reconcile call
        # re-probes, finds the proven project and catalog, and activates
        # without ever re-POSTing the onboarding.
        upstream.script(":loadCodeAssist", _ScriptedResponse(status=200, data=_load_confirmed()))
        upstream.script(":fetchAvailableModels", _ScriptedResponse(status=200, data=_catalog_payload()))
        reconciled = await service.activate(ACCOUNT_KEY, options=DIRECT_EGRESS)

        assert reconciled.outcome is AntigravityActivationOutcome.ACTIVATED
        assert upstream.posts(":onboardUser") == 1
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.ACTIVATED
        )
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.provider_project_id == PROJECT_ID


async def test_repeat_pending_call_over_the_fake_upstream_never_posts_again(
    file_session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upstream = _ScriptedUpstream()
    upstream.script(":loadCodeAssist", _ScriptedResponse(status=200, data=_load_missing_project()))
    upstream.script(":onboardUser", _ScriptedResponse(status=200, data=_onboard_pending()))
    upstream.script(
        "operations/onboard-1",
        *[_ScriptedResponse(status=200, data=_onboard_pending()) for _ in range(30)],
    )
    monkeypatch.setattr(antigravity_client_module, "lease_http_session", _UpstreamLease(upstream))

    async with file_session_factory() as session:
        accounts = ProviderAccountRepository(session, encryptor)
        await accounts.upsert(
            ProviderAccountSnapshot(
                provider=DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY),
                account_key=ACCOUNT_KEY,
                state=ProviderAccountState.ACTIVE,
            ),
            access_token=ACCESS_TOKEN,
            refresh_token=REFRESH_TOKEN,
        )
        activations = ProviderActivationRepository(session)
        service = AntigravityAccountActivationService(accounts, activations)

        assert (await service.activate(ACCOUNT_KEY, options=DIRECT_EGRESS)).outcome is (
            AntigravityActivationOutcome.PENDING
        )
        assert upstream.posts(":onboardUser") == 1

        # The record is still pending and upstream still reports no project:
        # the repeat call reconciles probe-first and stays pending.
        upstream.script(":loadCodeAssist", _ScriptedResponse(status=200, data=_load_missing_project()))
        repeat = await service.activate(ACCOUNT_KEY, options=DIRECT_EGRESS)

        assert repeat.outcome is AntigravityActivationOutcome.PENDING
        assert repeat.changed is False
        assert upstream.posts(":onboardUser") == 1
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, ACTIVATION_PROGRAM)
            is ProviderActivationState.PENDING
        )


async def test_activation_logs_and_results_carry_no_credential_material(
    file_session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    upstream = _ScriptedUpstream()
    upstream.script(":loadCodeAssist", _ScriptedResponse(status=200, data=_load_missing_project()))
    upstream.script(":onboardUser", _ScriptedResponse(status=200, data=_onboard_pending()))
    upstream.script(
        "operations/onboard-1",
        *[_ScriptedResponse(status=200, data=_onboard_pending()) for _ in range(30)],
    )
    monkeypatch.setattr(antigravity_client_module, "lease_http_session", _UpstreamLease(upstream))

    async with file_session_factory() as session:
        accounts = ProviderAccountRepository(session, encryptor)
        await accounts.upsert(
            ProviderAccountSnapshot(
                provider=DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY),
                account_key=ACCOUNT_KEY,
                state=ProviderAccountState.ACTIVE,
            ),
            access_token=ACCESS_TOKEN,
            refresh_token=REFRESH_TOKEN,
        )
        service = AntigravityAccountActivationService(accounts, ProviderActivationRepository(session))

        with caplog.at_level("INFO", logger="app.modules.account_providers.antigravity_activation"):
            result = await service.activate(ACCOUNT_KEY, options=DIRECT_EGRESS)

        assert result.outcome is AntigravityActivationOutcome.PENDING
        assert ACCESS_TOKEN not in repr(result)
        assert REFRESH_TOKEN not in repr(result)
        assert ACCESS_TOKEN not in str(result)
        assert ACCESS_TOKEN not in caplog.text
        assert REFRESH_TOKEN not in caplog.text
        assert "operations/onboard-1" not in caplog.text
