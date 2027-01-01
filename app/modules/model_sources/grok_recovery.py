from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app.db.models import ProviderAccountModelSync
from app.modules.account_providers.schemas import GrokAccessRecovery
from app.modules.account_providers.states import ProviderAccountState
from app.modules.model_sources.grok_policy import GROK_RENEWAL_RETRY_DELAY


@dataclass(frozen=True, slots=True)
class GrokRecovery:
    reason: GrokAccessRecovery | None = None
    retry_not_before: datetime | None = None

    @property
    def pending(self) -> bool:
        return self.reason in ("renewing", "retry")


@dataclass(slots=True)
class GrokRecoveryCounts:
    reauth: int = 0
    renewing: int = 0
    retry: int = 0


def grok_recovery(
    state: str,
    last_refresh: datetime,
    expires_at: datetime | None,
    sync: ProviderAccountModelSync | None,
    *,
    now: datetime,
) -> GrokRecovery | None:
    if state not in (ProviderAccountState.ACTIVE.value, ProviderAccountState.REAUTH_REQUIRED.value):
        return None
    if sync is not None and sync.attempted_at < last_refresh:
        sync = None
    if sync is not None and sync.status == "reauth_required":
        return GrokRecovery("rejected")
    if state == ProviderAccountState.REAUTH_REQUIRED.value:
        return GrokRecovery()
    if expires_at is None or expires_at > now:
        return None
    if sync is None or sync.grant_refreshed_at != last_refresh or sync.last_success_at is None:
        return GrokRecovery()
    if sync.status == "renewal_retry":
        return GrokRecovery("retry", sync.attempted_at + GROK_RENEWAL_RETRY_DELAY)
    if sync.status == "renewal_claimed":
        if timedelta(0) <= now - sync.attempted_at < timedelta(minutes=1):
            return GrokRecovery("renewing")
        return GrokRecovery("unconfirmed")
    if sync.status == "renewal_unconfirmed":
        return GrokRecovery("unconfirmed")
    if sync.status == "renewal_exhausted":
        return GrokRecovery("exhausted")
    return GrokRecovery()
