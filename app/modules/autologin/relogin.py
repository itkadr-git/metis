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
from app.modules.autologin.local.store import LocalAutologinStore, is_email_challenge, requires_manual_resume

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
class AutologinIdentity:
    n: int
    email: str | None
    onboarding_account_id: str | None


@dataclass(frozen=True, slots=True)
class AutologinRecordSnapshot(AutologinIdentity):
    """Non-secret autologin record projection used for eligibility checks."""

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
    step: str | None = None


@dataclass(frozen=True, slots=True)
class AutoReloginCoverage:
    ready: int
    pending: int
    stopped: int
    missing_credentials: int
    attention: int = 0
    needs_action: int = 0
    errors: int = 0
    running: int = 0
    queued: int = 0
    cooldown: int = 0
    email_code: int = 0
    blocked: int = 0
    attention_reauth: int = 0
    attention_active: int = 0
    attention_limited: int = 0
    stopped_reasons: dict[str, int] | None = None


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


def linked_pool_accounts(
    accounts: Sequence[MetisAccountView], records: Sequence[AutologinIdentity]
) -> dict[int, MetisAccountView]:
    """One-to-one console links only; a duplicate-repair candidate is not an operator target."""
    by_id = {account.account_id: account for account in accounts}
    by_email = {account.email.strip().casefold(): account for account in accounts}
    email_counts = Counter(account.email.strip().casefold() for account in accounts)
    owners = Counter(record.onboarding_account_id for record in records if record.onboarding_account_id)
    unowned = Counter(
        record.email.strip().casefold() for record in records if not record.onboarding_account_id and record.email
    )
    links: dict[int, MetisAccountView] = {}
    for record in records:
        email = (record.email or "").strip().casefold()
        if record.onboarding_account_id:
            owner = by_id.get(record.onboarding_account_id)
            if owner and owners[owner.account_id] == 1 and (not email or owner.email.strip().casefold() == email):
                links[record.n] = owner
        elif email and email_counts[email] == unowned[email] == 1:
            owner = by_email[email]
            if owner.account_id not in owners:
                links[record.n] = owner
    return links


def email_recovery_target(account: MetisAccountView | None, state: str, step: str | None) -> str | None:
    if account is None or account.status != AccountStatus.REAUTH_REQUIRED:
        return None
    if not is_email_challenge(state, step):
        return None
    return account.account_id


_STOP_STEPS = {
    "email_code": "email_code",
    "account_blocked": "account_blocked",
    "bad_password": "bad_password",
    "bad_totp": "bad_totp",
    "bad_email": "bad_email",
    "device_disabled": "device_disabled",
    "captcha": "captcha",
    "phone": "phone",
    "phone_page_not_reached": "phone",
    "country_not_set": "phone",
    "sms": "sms",
    "sms_code": "sms",
    "sms_channel_not_set": "sms",
    "owner_wait": "owner_wait",
    "browser": "browser",
    "browser_closed": "browser",
    "browser_dead": "browser",
    "cancelled": "cancelled",
    "rate_limited": "rate_limited",
    "too_many": "rate_limited",
}


def stop_reason(state: str, step: str | None, failures: int, has_error: bool) -> str:
    if isinstance(step, str) and (reason := _STOP_STEPS.get(step)) is not None:
        return reason
    if failures >= _MAX_FAILURES:
        return "retry_limit"
    if state == "rate_limited":
        return "rate_limited"
    return "other_error" if has_error else "no_reason"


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
    plan, skipped, _ = _plan_auto_relogin(accounts, records, now=now)
    return plan, skipped


def _plan_auto_relogin(
    accounts: Sequence[MetisAccountView],
    records: Sequence[AutologinRecordSnapshot],
    *,
    now: float,
) -> tuple[list[tuple[str, int]], dict[str, int], dict[str, int]]:
    stopped_reasons: Counter[str] = Counter()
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
        if record.active:
            skipped[_ACTIVE_ATTEMPT] += 1
            continue
        if requires_manual_resume(record.auto_state, record.step) or record.halt or record.failures >= _MAX_FAILURES:
            skipped[_HALTED] += 1
            stopped_reasons[stop_reason(record.auto_state, record.step, record.failures, record.has_error)] += 1
            continue
        if not record.credentials_complete:
            skipped[_CREDENTIALS_INCOMPLETE] += 1
            continue
        if record.in_queue:
            skipped[_ALREADY_QUEUED] += 1
            continue
        if now - record.last_attempt < _RETRY_GAP_SECONDS:
            skipped[_COOLDOWN] += 1
            continue
        plan.append((account.account_id, n))
    if skipped[_AMBIGUOUS_IDENTITY]:
        stopped_reasons[_AMBIGUOUS_IDENTITY] = skipped[_AMBIGUOUS_IDENTITY]
    return plan, dict(skipped), dict(stopped_reasons)


def auto_relogin_coverage(
    accounts: Sequence[MetisAccountView],
    *,
    store: LocalAutologinStore | None = None,
    now: float | None = None,
) -> AutoReloginCoverage:
    now = time.time() if now is None else now
    scheduler = AutoReloginScheduler(store or LocalAutologinStore.from_settings())
    records = scheduler._record_snapshots(now=now, coverage_only=True)
    plan, skipped, stopped_reasons = _plan_auto_relogin(accounts, records, now=now)
    links = linked_pool_accounts(accounts, [record for record in records if record.provider == "openai"])
    needs_action = errors = email_code = blocked = 0
    by_status: Counter[AccountStatus] = Counter()
    for record in records:
        account = links.get(record.n)
        if email_recovery_target(account, record.auto_state, record.step) is not None:
            email_code += 1
        if record.active or record.auto_state in {"auto_login", "running"}:
            continue
        if record.auto_state in {"need_phone", "need_sms_code", "need_help", "waiting_owner", "parked"}:
            needs_action += 1
        elif record.auto_state in {"failed", "rate_limited"} or record.halt or record.has_error:
            errors += 1
        else:
            continue
        if account is not None:
            by_status[account.status] += 1
            if account.status == AccountStatus.REAUTH_REQUIRED and record.step == "account_blocked":
                blocked += 1
    return AutoReloginCoverage(
        ready=len(plan),
        pending=sum(skipped.get(reason, 0) for reason in (_ALREADY_QUEUED, _ACTIVE_ATTEMPT, _COOLDOWN)),
        stopped=sum(skipped.get(reason, 0) for reason in (_HALTED, _AMBIGUOUS_IDENTITY)),
        missing_credentials=sum(skipped.get(reason, 0) for reason in (_NO_AUTOLOGIN_RECORD, _CREDENTIALS_INCOMPLETE)),
        attention=needs_action + errors,
        needs_action=needs_action,
        errors=errors,
        running=skipped.get(_ACTIVE_ATTEMPT, 0),
        queued=skipped.get(_ALREADY_QUEUED, 0),
        cooldown=skipped.get(_COOLDOWN, 0),
        email_code=email_code,
        blocked=blocked,
        attention_reauth=by_status[AccountStatus.REAUTH_REQUIRED],
        attention_active=by_status[AccountStatus.ACTIVE],
        attention_limited=by_status[AccountStatus.RATE_LIMITED],
        stopped_reasons=stopped_reasons,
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

    def _record_snapshots(self, *, now: float, coverage_only: bool = False) -> list[AutologinRecordSnapshot]:
        if coverage_only:
            records, queue_numbers = self._store.coverage_inventory()
            active_attempt = self._store.current_attempt(now)
        else:
            queue_numbers = {int(item["n"]) for item in self._store.queue_items()}
            active_attempt = self._store.current_attempt(now)
            records = self._store.list_accounts()
        snapshots: list[AutologinRecordSnapshot] = []
        for record in records:
            provider = self._store.supported_provider(record)
            if provider is None:
                continue
            n = int(record["n"])
            state = self._store.load_state(n)
            onboarding = self._store.view_onboarding(n) or {}
            try:
                credentials_complete = (
                    self._store.record_credentials_complete(n, provider)
                    if coverage_only
                    else self._store.credentials_complete(n)
                )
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
                    step=state.get("step"),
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
