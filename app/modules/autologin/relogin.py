"""Auto-relogin scheduler core for Metis accounts that need reauthentication.

Maps current Metis account identities onto internal autologin records and
enqueues eligible records into the existing durable sign-in queue. The tick
never claims an attempt and never starts a browser: claiming, the retry and
queue-start gaps, the halt/failure budget, and the single-active-attempt rule
stay owned by :meth:`LocalAutologinStore.claim_attempt` and the browser
supervisor.

The supervisor's relogin loop drives ``tick`` plus its bounded queue drain
while the internal autologin backend is enabled; this module itself stays
strictly enqueue-only.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field

from app.db.models import AccountStatus
from app.db.session import detach_session_objects, get_background_session
from app.modules.accounts.repository import AccountsRepository
from app.modules.autologin.local.store import LocalAutologinStore

logger = logging.getLogger(__name__)

# Mirrors of the claim gates kept private in LocalAutologinStore (the importer
# already follows this precedent): enqueue-side pre-checks only avoid queueing
# records the claim would bounce anyway. The claim remains the enforcement
# point; this scheduler never bypasses or redefines the gaps.
_RETRY_GAP_SECONDS = 30 * 60
_MAX_FAILURES = 3

# Fixed per-tick bounds (PRINCIPLES.md P2): one tick examines at most this
# many Metis accounts and writes at most this many queue entries, so a large
# pool cannot turn a tick into an unbounded batch.
_MAX_SCAN_PER_TICK = 200
_MAX_ENQUEUE_PER_TICK = 10

_NOT_REAUTH_REQUIRED = "not_reauth_required"
_NO_AUTOLOGIN_RECORD = "no_autologin_record"
_AMBIGUOUS_IDENTITY = "ambiguous_identity"
_ALREADY_QUEUED = "already_queued"
_ACTIVE_ATTEMPT = "active_attempt"
_CREDENTIALS_INCOMPLETE = "credentials_incomplete"
_HALTED = "halted"
_COOLDOWN = "cooldown"
_SCAN_BUDGET = "scan_budget"
_ENQUEUE_BUDGET = "enqueue_budget"


@dataclass(frozen=True, slots=True)
class MetisAccountView:
    """Non-secret account projection used for identity mapping."""

    account_id: str
    email: str
    status: AccountStatus
    chatgpt_account_id: str | None = None
    workspace_id: str | None = None


@dataclass(frozen=True, slots=True)
class AutologinRecordSnapshot:
    """Non-secret autologin record projection used for eligibility checks."""

    n: int
    email: str | None
    onboarding_account_id: str | None
    credentials_complete: bool
    halt: bool
    failures: int
    last_attempt: float
    in_queue: bool
    active: bool
    onboarding_pending: bool = False
    provider: str = "openai"
    auto_state: str = "idle"
    has_error: bool = False


@dataclass(frozen=True, slots=True)
class AutoReloginCoverage:
    ready: int
    pending: int
    stopped: int
    missing_credentials: int
    attention: int = 0
    needs_action: int = 0
    errors: int = 0
    attention_account_ids: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ReloginTickReport:
    """Tick outcome. Carries record numbers and counts only — never emails,
    credentials, or token material."""

    scanned_accounts: int
    enqueued_records: tuple[int, ...]
    skipped: dict[str, int] = field(default_factory=dict)
    scan_truncated: bool = False


async def load_metis_account_views() -> list[MetisAccountView]:
    """Load the non-secret account projection for every listed Metis account.

    ``AccountsRepository.list_accounts`` already excludes rows marked for
    background deletion, so pending-deletion accounts are never considered.
    """
    async with get_background_session() as session:
        accounts = await AccountsRepository(session).list_accounts()
        views = [
            MetisAccountView(
                account_id=account.id,
                email=account.email,
                status=account.status,
                chatgpt_account_id=account.chatgpt_account_id,
                workspace_id=account.workspace_id,
            )
            for account in accounts
        ]
        detach_session_objects(session)
        return views


def _autologin_attention_kind(record: AutologinRecordSnapshot) -> str | None:
    if record.active or record.auto_state in {"auto_login", "running"}:
        return None
    if record.auto_state in {"need_phone", "need_sms_code", "need_help", "waiting_owner", "parked"}:
        return "attention"
    if record.auto_state in {"failed", "rate_limited"} or record.halt or record.has_error:
        return "errors"
    return None


def _autologin_attention_counts(records: Sequence[AutologinRecordSnapshot]) -> tuple[int, int]:
    needs_action = errors = 0
    for record in records:
        kind = _autologin_attention_kind(record)
        needs_action += kind == "attention"
        errors += kind == "errors"
    return needs_action, errors


def _autologin_attention_account_ids(
    accounts: Sequence[MetisAccountView], records: Sequence[AutologinRecordSnapshot]
) -> frozenset[str]:
    records = [record for record in records if record.provider == "openai"]
    owned: dict[str, list[int]] = {}
    by_email: dict[str, list[int]] = {}
    for record in records:
        if record.onboarding_account_id:
            owned.setdefault(record.onboarding_account_id, []).append(record.n)
        elif record.email:
            by_email.setdefault(record.email.strip().casefold(), []).append(record.n)
    accounts_by_id = {account.account_id: account for account in accounts}
    result: set[str] = set()
    for account in accounts:
        matched = owned.get(account.account_id, [])
        if len(matched) > 1:
            continue
        if not matched:
            account_email = account.email.strip().casefold()
            candidates = by_email.get(account_email, [])
            if not candidates and account.chatgpt_account_id:
                candidates = [
                    record.n
                    for record in records
                    if record.onboarding_account_id
                    and record.email
                    and record.email.strip().casefold() == account_email
                    and (owner := accounts_by_id.get(record.onboarding_account_id)) is not None
                    and owner.chatgpt_account_id == account.chatgpt_account_id
                    and owner.workspace_id == account.workspace_id
                    and owner.email.strip().casefold() == account_email
                ]
            if len(candidates) != 1:
                continue
            matched = candidates
        record = next(item for item in records if item.n == matched[0])
        if _autologin_attention_kind(record) is not None:
            result.add(account.account_id)
    return frozenset(result)


def plan_auto_relogin(
    accounts: Sequence[MetisAccountView],
    records: Sequence[AutologinRecordSnapshot],
    *,
    now: float,
) -> tuple[list[tuple[str, int]], dict[str, int]]:
    """Map reauth-required Metis accounts to eligible autologin records.

    Returns the enqueue plan as ``(account_id, record_n)`` pairs plus a
    per-reason skip counter. Pure function: no store, database, or clock
    access.
    """
    records = [record for record in records if record.provider == "openai"]
    skipped: Counter[str] = Counter()
    owned: dict[str, list[int]] = {}
    by_email: dict[str, list[int]] = {}
    for record in records:
        if record.onboarding_account_id:
            owned.setdefault(record.onboarding_account_id, []).append(record.n)
        elif record.email:
            by_email.setdefault(record.email.strip().casefold(), []).append(record.n)

    accounts_by_id = {account.account_id: account for account in accounts}
    plan: list[tuple[str, int]] = []
    suppressed: set[int] = {record.n for record in records if record.in_queue or record.active}
    for account in accounts:
        if account.status is not AccountStatus.REAUTH_REQUIRED:
            skipped[_NOT_REAUTH_REQUIRED] += 1
            continue
        matched = owned.get(account.account_id, [])
        if len(matched) > 1:
            skipped[_AMBIGUOUS_IDENTITY] += 1
            continue
        if not matched:
            account_email = account.email.strip().casefold()
            candidates = by_email.get(account_email, [])
            if not candidates and account.chatgpt_account_id:
                candidates = [
                    record.n
                    for record in records
                    if record.onboarding_account_id
                    and record.email
                    and record.email.strip().casefold() == account_email
                    and (owner := accounts_by_id.get(record.onboarding_account_id)) is not None
                    and owner.chatgpt_account_id == account.chatgpt_account_id
                    and owner.workspace_id == account.workspace_id
                    and owner.email.strip().casefold() == account_email
                ]
            if not candidates:
                skipped[_NO_AUTOLOGIN_RECORD] += 1
                continue
            if len(candidates) > 1:
                skipped[_AMBIGUOUS_IDENTITY] += 1
                continue
            matched = candidates
        n = matched[0]
        record = next(item for item in records if item.n == n)
        if n in suppressed:
            skipped[_ALREADY_QUEUED if record.in_queue else _ACTIVE_ATTEMPT] += 1
            continue
        if not record.credentials_complete:
            skipped[_CREDENTIALS_INCOMPLETE] += 1
            continue
        if record.halt or record.failures >= _MAX_FAILURES:
            skipped[_HALTED] += 1
            continue
        if now - record.last_attempt < _RETRY_GAP_SECONDS:
            skipped[_COOLDOWN] += 1
            continue
        plan.append((account.account_id, n))
    return plan, dict(skipped)


def auto_relogin_coverage(
    accounts: Sequence[MetisAccountView],
    *,
    store: LocalAutologinStore | None = None,
    now: float | None = None,
) -> AutoReloginCoverage:
    now = time.time() if now is None else now
    scheduler = AutoReloginScheduler(store or LocalAutologinStore.from_settings())
    records = scheduler._record_snapshots(now=now)
    plan, skipped = plan_auto_relogin(accounts, records, now=now)
    needs_action, errors = _autologin_attention_counts(records)
    return AutoReloginCoverage(
        ready=len(plan),
        pending=sum(skipped.get(reason, 0) for reason in (_ALREADY_QUEUED, _ACTIVE_ATTEMPT, _COOLDOWN)),
        stopped=sum(skipped.get(reason, 0) for reason in (_HALTED, _AMBIGUOUS_IDENTITY)),
        missing_credentials=sum(skipped.get(reason, 0) for reason in (_NO_AUTOLOGIN_RECORD, _CREDENTIALS_INCOMPLETE)),
        attention=needs_action + errors,
        needs_action=needs_action,
        errors=errors,
        attention_account_ids=_autologin_attention_account_ids(accounts, records),
    )


class AutoReloginScheduler:
    """One-tick scheduler core: map, filter, enqueue. Nothing more."""

    def __init__(
        self,
        store: LocalAutologinStore,
        *,
        accounts_loader: Callable[[], Awaitable[Sequence[MetisAccountView]]] | None = None,
        max_scan_per_tick: int = _MAX_SCAN_PER_TICK,
        max_enqueue_per_tick: int = _MAX_ENQUEUE_PER_TICK,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._store = store
        self._accounts_loader = accounts_loader or load_metis_account_views
        self._max_scan_per_tick = max_scan_per_tick
        self._max_enqueue_per_tick = max_enqueue_per_tick
        self._clock = clock
        self._scan_offset = 0

    async def tick(self) -> ReloginTickReport:
        now = self._clock()
        accounts = sorted(
            await self._accounts_loader(),
            key=lambda account: (account.email.strip().casefold(), account.account_id),
        )
        account_count = len(accounts)
        scan_truncated = account_count > self._max_scan_per_tick
        skipped_extra: Counter[str] = Counter()
        if scan_truncated:
            skipped_extra[_SCAN_BUDGET] = account_count - self._max_scan_per_tick
            start = self._scan_offset % account_count
            rotated = accounts[start:] + accounts[:start]
            accounts = rotated[: self._max_scan_per_tick]
            self._scan_offset = (start + len(accounts)) % account_count
        else:
            self._scan_offset = 0
        records = self._record_snapshots(now=now)
        plan, skipped = plan_auto_relogin(accounts, records, now=now)
        skipped.update(skipped_extra)
        enqueued: list[int] = []
        for _, n in plan:
            if len(enqueued) >= self._max_enqueue_per_tick:
                skipped[_ENQUEUE_BUDGET] = len(plan) - len(enqueued)
                break
            self._store.enqueue(n, now=now)
            enqueued.append(n)
        if enqueued:
            logger.info("Auto-relogin scheduler enqueued %d autologin record(s)", len(enqueued))
        return ReloginTickReport(
            scanned_accounts=len(accounts) + (skipped_extra[_SCAN_BUDGET] if scan_truncated else 0),
            enqueued_records=tuple(enqueued),
            skipped=dict(skipped),
            scan_truncated=scan_truncated,
        )

    def _record_snapshots(self, *, now: float) -> list[AutologinRecordSnapshot]:
        queue_numbers = {int(item["n"]) for item in self._store.queue_items()}
        active_attempt = self._store.current_attempt(now)
        snapshots: list[AutologinRecordSnapshot] = []
        for record in self._store.list_accounts():
            provider = self._store.supported_provider(record)
            if provider is None:
                continue
            n = int(record["n"])
            state = self._store.load_state(n)
            onboarding = self._store.view_onboarding(n) or {}
            try:
                credentials_complete = self._store.credentials_complete(n)
            except ValueError:
                credentials_complete = False
            snapshots.append(
                AutologinRecordSnapshot(
                    n=n,
                    email=str(record["email"]) if record.get("email") else None,
                    onboarding_account_id=(str(account_id) if (account_id := onboarding.get("account_id")) else None),
                    credentials_complete=credentials_complete,
                    halt=bool(state.get("halt")),
                    failures=int(state.get("failures", 0) or 0),
                    last_attempt=float(state.get("last_attempt", 0) or 0),
                    in_queue=n in queue_numbers,
                    active=bool(active_attempt and active_attempt.get("n") == n) or self._store.is_active(n, now),
                    onboarding_pending=onboarding.get("state") == "pending",
                    provider=provider,
                    auto_state=str(state.get("state") or "idle"),
                    has_error=bool(state.get("error")),
                )
            )
        return snapshots


def build_auto_relogin_tick() -> AutoReloginScheduler:
    """Build the tick runner owned by the supervisor's relogin loop (internal backend only).

    Deliberately not named ``build_*_scheduler``: the supervisor owns the loop
    (like the SMS autopilot), so this is not one of the app lifespan's
    background schedulers.
    """
    return AutoReloginScheduler(LocalAutologinStore.from_settings())
