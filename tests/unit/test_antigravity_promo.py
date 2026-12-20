"""Two-factor operator-assisted Antigravity promo activation over the isolated store.

Every test runs on a throwaway file SQLite database (``/tmp/metis-antigravity-promo.sqlite3``,
removed by the fixture on setup and teardown) built through
``Base.metadata.create_all`` with ``PRAGMA foreign_keys=ON`` and a fake probe
seam, so no test reaches the network. Focus: ``start`` creates a pending
record and returns only the official Google One plans URL; ``complete``
activates only on an explicit operator confirmation of this promo on the same
account plus a probe-proven entitlement; a missing confirmation, a
mismatched confirmation and an entitlement that has not appeared keep the
record pending or refuse without writes; the account-activation program, the
lifecycle axis and Gemini stay untouched; and results and errors carry no
credential material.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.clients.antigravity import (
    ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE,
    AntigravityClientError,
    AntigravityEligibilityVerdict,
)
from app.core.crypto import TokenEncryptor
from app.db.models import Base, ProviderActivation
from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.activations import ProviderActivationRepository
from app.modules.account_providers.antigravity_activation import (
    AntigravityActivationEvidence,
    AntigravityActivationProbe,
    AntigravityActivationProbeOptions,
)
from app.modules.account_providers.antigravity_promo import (
    GOOGLE_ONE_PLANS_URL,
    PROMO_PROGRAM,
    AntigravityPromoActivationService,
    AntigravityPromoConfirmation,
    AntigravityPromoOutcome,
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

ACCOUNT_KEY = "acct-google-promo-1"
OTHER_ACCOUNT_KEY = "acct-google-promo-2"
ACCESS_TOKEN = "at-antigravity-promo-1"
REFRESH_TOKEN = "rt-antigravity-promo-1"
PROJECT_ID = "proj-antigravity-promo-1"
CATALOG = ("gemini-3-flash", "gemini-3-pro")
OPERATOR = "ops-lead-1"
CAMPAIGN = "launch-q1"

PROMO_DB_PATH = Path("/tmp/metis-antigravity-promo.sqlite3")
PROMO_DB_URL = f"sqlite+aiosqlite:///{PROMO_DB_PATH}"


@pytest.fixture
async def session_factory() -> AsyncIterator[Callable[[], AsyncSession]]:
    PROMO_DB_PATH.unlink(missing_ok=True)
    engine = create_async_engine(PROMO_DB_URL)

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
    PROMO_DB_PATH.unlink(missing_ok=True)


@pytest.fixture
def encryptor() -> TokenEncryptor:
    return TokenEncryptor(key=Fernet.generate_key())


def _evidence(
    verdict: AntigravityEligibilityVerdict,
    *,
    denial_reason: str | None = None,
    catalog: tuple[str, ...] = CATALOG,
) -> AntigravityActivationEvidence:
    """The entitlement evidence a probe would return for the given verdict."""

    confirmed = verdict is AntigravityEligibilityVerdict.CONFIRMED
    return AntigravityActivationEvidence(
        verdict=verdict,
        denial_reason=denial_reason,
        project_id=PROJECT_ID if confirmed else None,
        tier_id="tier-pro" if confirmed else None,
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

    def set_evidence(self, evidence: AntigravityActivationEvidence) -> None:
        """Swap in the evidence the next probe call returns."""

        self._evidence = evidence
        self._error = None

    async def __call__(
        self, credentials: ProviderAccountCredentials, options: AntigravityActivationProbeOptions
    ) -> AntigravityActivationEvidence:
        self.calls.append((credentials, options))
        if self._error is not None:
            raise self._error
        assert self._evidence is not None, "unexpected probe call"
        return self._evidence


def _service(
    session: AsyncSession,
    encryptor: TokenEncryptor,
    probe: AntigravityActivationProbe,
) -> AntigravityPromoActivationService:
    return AntigravityPromoActivationService(
        ProviderAccountRepository(session, encryptor),
        ProviderActivationRepository(session),
        probe=probe,
    )


def _confirmation(
    account_key: str = ACCOUNT_KEY,
    *,
    operator: str = OPERATOR,
    campaign_reference: str | None = None,
    program: ActivationProgram = PROMO_PROGRAM,
) -> AntigravityPromoConfirmation:
    return AntigravityPromoConfirmation(
        account_key=account_key,
        operator=operator,
        campaign_reference=campaign_reference,
        program=program,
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


# -- start: pending and the official URL ---------------------------------------


async def test_start_creates_pending_and_returns_only_the_official_plans_url(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        result = await service.start(ACCOUNT_KEY)

        assert result.outcome is AntigravityPromoOutcome.PENDING
        assert result.changed is True
        # The one external reference is the official Google One plans URL,
        # exactly as published -- no localized, query-signed variant.
        assert result.plans_url == "https://one.google.com/about/google-ai-plans/"
        assert result.plans_url == GOOGLE_ONE_PLANS_URL
        assert probe.calls == []

        activations = ProviderActivationRepository(session)
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, PROMO_PROGRAM)
            is ProviderActivationState.PENDING
        )
        # Only the promo row exists; the account-activation program has none.
        rows = await _activation_rows(session)
        assert [(row.provider_key, row.account_key, row.program, row.state) for row in rows] == [
            (ProviderKey.ANTIGRAVITY.value, ACCOUNT_KEY, PROMO_PROGRAM.value, ProviderActivationState.PENDING.value)
        ]

        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.state == ProviderAccountState.ACTIVE.value
        credentials = accounts.decrypt_credentials(row)
        assert credentials.access_token == ACCESS_TOKEN
        assert credentials.refresh_token == REFRESH_TOKEN


async def test_restart_of_a_pending_promo_is_an_idempotent_reissue_of_the_url(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        first = await service.start(ACCOUNT_KEY)
        second = await service.start(ACCOUNT_KEY)

        assert second.outcome is AntigravityPromoOutcome.PENDING
        assert second.changed is False
        assert second.plans_url == first.plans_url == GOOGLE_ONE_PLANS_URL
        assert probe.calls == []
        assert len(await _activation_rows(session)) == 1


async def test_start_of_an_activated_promo_is_refused_without_a_write(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)
        assert (await service.start(ACCOUNT_KEY)).outcome is AntigravityPromoOutcome.PENDING
        assert (await service.complete(ACCOUNT_KEY, _confirmation())).outcome is AntigravityPromoOutcome.ACTIVATED

        result = await service.start(ACCOUNT_KEY)

        assert result.outcome is AntigravityPromoOutcome.ALREADY_ACTIVATED
        assert result.changed is False
        assert result.plans_url is None
        assert len(await _activation_rows(session)) == 1


async def test_start_of_a_missing_account_is_a_typed_refusal(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        result = await service.start("absent-account")

        assert result.outcome is AntigravityPromoOutcome.ACCOUNT_MISSING
        assert result.changed is False
        assert result.plans_url is None
        assert probe.calls == []
        assert await _activation_rows(session) == []


# -- complete: both factors -----------------------------------------------------


async def test_confirmation_and_proven_entitlement_activate_the_promo(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        accounts = await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)
        assert (await service.start(ACCOUNT_KEY)).outcome is AntigravityPromoOutcome.PENDING

        result = await service.complete(ACCOUNT_KEY, _confirmation())

        assert result.outcome is AntigravityPromoOutcome.ACTIVATED
        assert result.changed is True
        assert result.verdict is AntigravityEligibilityVerdict.CONFIRMED
        assert result.project_id == PROJECT_ID
        assert result.tier_id == "tier-pro"
        assert result.catalog_model_count == len(CATALOG)
        assert result.plans_url is None
        assert result.campaign_reference is None

        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (PROMO_PROGRAM.value, ProviderActivationState.ACTIVATED.value)
        ]
        # The probe received the stored credentials and the default options.
        assert len(probe.calls) == 1
        handed_credentials, handed_options = probe.calls[0]
        assert handed_credentials.access_token == ACCESS_TOKEN
        assert handed_credentials.refresh_token == REFRESH_TOKEN
        assert handed_options == AntigravityActivationProbeOptions()
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.state == ProviderAccountState.ACTIVE.value
        stored = accounts.decrypt_credentials(row)
        assert stored.access_token == ACCESS_TOKEN
        assert stored.refresh_token == REFRESH_TOKEN


async def test_campaign_reference_is_echoed_on_the_result_and_never_stored(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)
        await service.start(ACCOUNT_KEY)

        result = await service.complete(ACCOUNT_KEY, _confirmation(campaign_reference=f"  {CAMPAIGN}  "))

        assert result.outcome is AntigravityPromoOutcome.ACTIVATED
        assert result.campaign_reference == CAMPAIGN
        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (PROMO_PROGRAM.value, ProviderActivationState.ACTIVATED.value)
        ]
        assert all(CAMPAIGN not in str(value) for row in rows for value in vars(row).values())


async def test_repeat_completion_after_activation_is_an_idempotent_fast_path(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)
        await service.start(ACCOUNT_KEY)
        assert (await service.complete(ACCOUNT_KEY, _confirmation())).outcome is AntigravityPromoOutcome.ACTIVATED
        assert len(probe.calls) == 1

        # A broken probe proves the fast path never re-probes.
        failing = _RecordingProbe(error=AntigravityClientError("transport_error", ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE))
        repeat = _service(session, encryptor, failing)

        result = await repeat.complete(ACCOUNT_KEY, _confirmation())

        assert result.outcome is AntigravityPromoOutcome.ALREADY_ACTIVATED
        assert result.changed is False
        assert failing.calls == []
        assert len(await _activation_rows(session)) == 1


# -- complete: missing or mismatched confirmation -------------------------------


async def test_complete_without_a_confirmation_is_a_typed_refusal(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)
        await service.start(ACCOUNT_KEY)

        result = await service.complete(ACCOUNT_KEY)

        assert result.outcome is AntigravityPromoOutcome.CONFIRMATION_REFUSED
        assert result.changed is False
        assert probe.calls == []
        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (PROMO_PROGRAM.value, ProviderActivationState.PENDING.value)
        ]


@pytest.mark.parametrize(
    ("confirmation", "label"),
    [
        (_confirmation(OTHER_ACCOUNT_KEY), "another account"),
        (_confirmation(program=ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION), "another program"),
        (_confirmation(operator="   "), "unnamed operator"),
        (_confirmation(campaign_reference="c" * 257), "overlong campaign reference"),
    ],
)
async def test_mismatched_confirmations_are_refused_before_any_probe_or_write(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    confirmation: AntigravityPromoConfirmation,
    label: str,
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)
        await service.start(ACCOUNT_KEY)

        result = await service.complete(ACCOUNT_KEY, confirmation)

        assert result.outcome is AntigravityPromoOutcome.CONFIRMATION_REFUSED, label
        assert result.changed is False
        assert probe.calls == []
        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (PROMO_PROGRAM.value, ProviderActivationState.PENDING.value)
        ]


async def test_complete_without_a_started_promo_is_refused(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        result = await service.complete(ACCOUNT_KEY, _confirmation())

        assert result.outcome is AntigravityPromoOutcome.PROMO_NOT_STARTED
        assert result.changed is False
        assert probe.calls == []
        assert await _activation_rows(session) == []


# -- complete: entitlement has not appeared yet ---------------------------------


@pytest.mark.parametrize(
    ("verdict", "denial_reason"),
    [
        (AntigravityEligibilityVerdict.MISSING_PROJECT, None),
        (AntigravityEligibilityVerdict.INELIGIBLE, "VALIDATION_REQUIRED"),
        (AntigravityEligibilityVerdict.UNKNOWN, None),
    ],
)
async def test_unproven_entitlement_keeps_the_promo_pending_without_re_redemption(
    session_factory: Callable[[], AsyncSession],
    encryptor: TokenEncryptor,
    verdict: AntigravityEligibilityVerdict,
    denial_reason: str | None,
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(verdict, denial_reason=denial_reason))
        service = _service(session, encryptor, probe)
        await service.start(ACCOUNT_KEY)

        result = await service.complete(ACCOUNT_KEY, _confirmation(campaign_reference=CAMPAIGN))

        assert result.outcome is AntigravityPromoOutcome.ENTITLEMENT_PENDING
        assert result.changed is False
        assert result.verdict is verdict
        assert result.denial_reason == denial_reason
        assert result.campaign_reference == CAMPAIGN
        # No re-redemption: no new plans URL, and the record stays pending --
        # not failed, not reset to not_activated.
        assert result.plans_url is None
        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (PROMO_PROGRAM.value, ProviderActivationState.PENDING.value)
        ]


async def test_confirmed_membership_with_an_empty_catalog_stays_pending(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED, catalog=()))
        service = _service(session, encryptor, probe)
        await service.start(ACCOUNT_KEY)

        result = await service.complete(ACCOUNT_KEY, _confirmation())

        assert result.outcome is AntigravityPromoOutcome.ENTITLEMENT_PENDING
        assert result.changed is False
        assert result.verdict is AntigravityEligibilityVerdict.CONFIRMED
        assert result.catalog_model_count == 0
        assert result.plans_url is None
        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (PROMO_PROGRAM.value, ProviderActivationState.PENDING.value)
        ]


async def test_completion_after_the_entitlement_appears_needs_no_new_start(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.UNKNOWN))
        service = _service(session, encryptor, probe)
        await service.start(ACCOUNT_KEY)
        assert (await service.complete(ACCOUNT_KEY, _confirmation())).outcome is (
            AntigravityPromoOutcome.ENTITLEMENT_PENDING
        )

        probe.set_evidence(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        result = await service.complete(ACCOUNT_KEY, _confirmation())

        assert result.outcome is AntigravityPromoOutcome.ACTIVATED
        assert result.changed is True
        assert result.catalog_model_count == len(CATALOG)
        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (PROMO_PROGRAM.value, ProviderActivationState.ACTIVATED.value)
        ]


async def test_probe_failure_refuses_completion_without_a_write(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(error=AntigravityClientError("transport_error", ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE))
        service = _service(session, encryptor, probe)
        await service.start(ACCOUNT_KEY)

        result = await service.complete(ACCOUNT_KEY, _confirmation())

        assert result.outcome is AntigravityPromoOutcome.PROBE_FAILED
        assert result.changed is False
        assert result.verdict is None
        assert result.denial_reason is None
        assert result.plans_url is None
        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (PROMO_PROGRAM.value, ProviderActivationState.PENDING.value)
        ]


async def test_revoked_promo_requires_a_new_start_before_completion(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        activations = ProviderActivationRepository(session)
        # The declared graph reaches revoked only through activated.
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, PROMO_PROGRAM, ProviderActivationState.ACTIVATED
        )
        await activations.set_state(
            ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, PROMO_PROGRAM, ProviderActivationState.REVOKED
        )
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        refused = await service.complete(ACCOUNT_KEY, _confirmation())
        assert refused.outcome is AntigravityPromoOutcome.PROMO_NOT_STARTED
        assert refused.changed is False
        assert probe.calls == []
        assert (
            await activations.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY, PROMO_PROGRAM)
            is ProviderActivationState.REVOKED
        )

        # The declared graph allows the operator restart: revoked -> pending.
        restarted = await service.start(ACCOUNT_KEY)
        assert restarted.outcome is AntigravityPromoOutcome.PENDING
        assert restarted.changed is True
        assert restarted.plans_url == GOOGLE_ONE_PLANS_URL
        assert (await service.complete(ACCOUNT_KEY, _confirmation())).outcome is AntigravityPromoOutcome.ACTIVATED


# -- isolation: promo, account activation, lifecycle, Gemini --------------------


async def test_promo_workflow_never_touches_account_activation_lifecycle_or_gemini(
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
            access_token="at-gemini-promo-1",
            refresh_token="rt-gemini-promo-1",
        )
        activations = ProviderActivationRepository(session)
        # A pre-existing activated account-activation record proves the promo
        # workflow leaves the sibling program alone.
        await activations.set_state(
            ProviderKey.ANTIGRAVITY,
            ACCOUNT_KEY,
            ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION,
            ProviderActivationState.ACTIVATED,
        )
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        assert (await service.start(ACCOUNT_KEY)).outcome is AntigravityPromoOutcome.PENDING
        assert (await service.complete(ACCOUNT_KEY, _confirmation())).outcome is AntigravityPromoOutcome.ACTIVATED

        rows = await _activation_rows(session)
        assert [(row.program, row.state) for row in rows] == [
            (ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION.value, ProviderActivationState.ACTIVATED.value),
            (PROMO_PROGRAM.value, ProviderActivationState.ACTIVATED.value),
        ]
        # Gemini declares no activation programs: the same Google account key
        # on Gemini has no activation axis at all.
        with pytest.raises(UnsupportedActivationProgramError):
            await activations.get(ProviderKey.GEMINI, ACCOUNT_KEY, PROMO_PROGRAM)
        gemini_row = await accounts.get(ProviderKey.GEMINI, ACCOUNT_KEY)
        antigravity_row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert gemini_row is not None and antigravity_row is not None
        assert gemini_row.state == ProviderAccountState.ACTIVE.value
        assert antigravity_row.state == ProviderAccountState.ACTIVE.value
        gemini_credentials = accounts.decrypt_credentials(gemini_row)
        assert gemini_credentials.access_token == "at-gemini-promo-1"


# -- credential safety ----------------------------------------------------------


async def test_results_and_refusals_carry_no_credential_material(
    session_factory: Callable[[], AsyncSession], encryptor: TokenEncryptor
) -> None:
    async with session_factory() as session:
        await _store_antigravity_account(session, encryptor)
        probe = _RecordingProbe(_evidence(AntigravityEligibilityVerdict.CONFIRMED))
        service = _service(session, encryptor, probe)

        started = await service.start(ACCOUNT_KEY)
        assert started.plans_url == GOOGLE_ONE_PLANS_URL
        assert ACCESS_TOKEN not in repr(started)
        assert REFRESH_TOKEN not in repr(started)

        activated = await service.complete(ACCOUNT_KEY, _confirmation())
        assert ACCESS_TOKEN not in repr(activated)
        assert REFRESH_TOKEN not in repr(activated)
        assert ACCESS_TOKEN not in str(activated.outcome.value)

        pending = await service.complete("absent-account", _confirmation("absent-account"))
        assert pending.outcome is AntigravityPromoOutcome.PROMO_NOT_STARTED
        assert ACCESS_TOKEN not in repr(pending)
        assert REFRESH_TOKEN not in repr(pending)

        await _store_antigravity_account(session, encryptor, account_key=OTHER_ACCOUNT_KEY)
        await service.start(OTHER_ACCOUNT_KEY)
        failed = _service(
            session,
            encryptor,
            _RecordingProbe(error=AntigravityClientError("transport_error", ANTIGRAVITY_TRANSPORT_ERROR_MESSAGE)),
        )
        probe_failed = await failed.complete(OTHER_ACCOUNT_KEY, _confirmation(OTHER_ACCOUNT_KEY))
        assert probe_failed.outcome is AntigravityPromoOutcome.PROBE_FAILED
        assert ACCESS_TOKEN not in repr(probe_failed)
        assert REFRESH_TOKEN not in repr(probe_failed)
        assert probe_failed.verdict is None and probe_failed.denial_reason is None
