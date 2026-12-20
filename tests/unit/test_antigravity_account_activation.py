"""Proof-gated Antigravity account activation over the isolated store.

Every test runs on a throwaway in-memory SQLite database built through
``Base.metadata.create_all`` with ``PRAGMA foreign_keys=ON`` (the same harness
as the activation-repository tests) and a fake probe seam, so no test reaches
the network. Focus: a registered account activates only the separate
``antigravity_account_activation`` program; missing, unknown, ineligible and
empty-catalog evidence never activates; the promo axis, the lifecycle axis
and Gemini stay untouched; and results and errors carry no credential
material.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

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
    return AntigravityActivationEvidence(
        verdict=verdict,
        denial_reason=denial_reason,
        project_id=project_id if confirmed else None,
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
) -> AntigravityAccountActivationService:
    return AntigravityAccountActivationService(
        ProviderAccountRepository(session, encryptor),
        ProviderActivationRepository(session),
        probe=probe,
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

        # The lifecycle axis and the stored credentials stay exactly as they
        # were: activation never re-imports or re-encrypts the account.
        row = await accounts.get(ProviderKey.ANTIGRAVITY, ACCOUNT_KEY)
        assert row is not None
        assert row.state == ProviderAccountState.ACTIVE.value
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
        (AntigravityEligibilityVerdict.MISSING_PROJECT, None),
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
