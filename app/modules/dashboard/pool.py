from __future__ import annotations

from datetime import datetime

from app.core.crypto import TokenEncryptor
from app.core.utils.time import naive_utc_to_epoch
from app.db.models import Account, AccountStatus
from app.modules.accounts.schemas import AccountSummary
from app.modules.autologin.relogin import AutoReloginCoverage
from app.modules.dashboard.schemas import AutologinUnavailable, DashboardGrokQuotas, DashboardPoolSummary
from app.modules.model_sources.grok_recovery import GrokRecoveryCounts
from app.modules.proxy.account_eligibility import account_access_token_expires_at, pool_routable


def build_pool_summary(
    accounts: list[Account],
    summaries: list[AccountSummary],
    *,
    now: datetime,
    encryptor: TokenEncryptor,
    autologin: AutoReloginCoverage | AutologinUnavailable,
    grok: GrokRecoveryCounts,
    grok_quotas: DashboardGrokQuotas | None = None,
    grok_unsupported_models: list[str] | None = None,
) -> DashboardPoolSummary:
    by_id = {summary.account_id: summary for summary in summaries}
    today = now.date()
    now_epoch = naive_utc_to_epoch(now)
    active = routable = reauth = reauth_routable = limited = expired = 0
    primary = secondary = monthly = 0.0

    for account in accounts:
        status = account.status
        active += status == AccountStatus.ACTIVE
        reauth += status == AccountStatus.REAUTH_REQUIRED
        limited += status == AccountStatus.RATE_LIMITED
        expired += account.subscription_expires_on is not None and account.subscription_expires_on < today
        expires_at = (
            account_access_token_expires_at(account, encryptor) if status == AccountStatus.REAUTH_REQUIRED else None
        )
        if not pool_routable(account, access_expires_at=expires_at, now=now_epoch):
            continue

        routable += 1
        reauth_routable += status == AccountStatus.REAUTH_REQUIRED
        summary = by_id[account.id]
        if summary.plan_type == "free" or summary.window_minutes_monthly is not None:
            monthly += summary.capacity_credits_monthly or 0.0
            continue
        if summary.window_minutes_primary is not None or summary.window_minutes_secondary is None:
            primary += summary.capacity_credits_primary or 0.0
        secondary += summary.capacity_credits_secondary or 0.0

    recovery = autologin if isinstance(autologin, AutoReloginCoverage) else None
    return DashboardPoolSummary(
        total_accounts=len(accounts),
        active_accounts=active,
        routable_accounts=routable,
        reauth_required_accounts=reauth,
        reauth_routable_accounts=reauth_routable,
        rate_limited_accounts=limited,
        autologin_coverage=autologin if isinstance(autologin, str) else "measured",
        autologin_running_accounts=recovery.running if recovery else None,
        autologin_queued_accounts=recovery.queued if recovery else None,
        autologin_cooldown_accounts=recovery.cooldown if recovery else None,
        autologin_email_code_accounts=recovery.email_code if recovery else None,
        autologin_blocked_accounts=recovery.blocked if recovery else None,
        autologin_attention_reauth_records=recovery.attention_reauth if recovery else None,
        autologin_attention_active_records=recovery.attention_active if recovery else None,
        autologin_attention_limited_records=recovery.attention_limited if recovery else None,
        autologin_ready_accounts=recovery.ready if recovery else None,
        autologin_pending_accounts=recovery.pending if recovery else None,
        autologin_stopped_accounts=recovery.stopped if recovery else None,
        autologin_stopped_reasons=recovery.stopped_reasons if recovery else None,
        autologin_attention_accounts=recovery.attention if recovery else None,
        autologin_needs_action_accounts=recovery.needs_action if recovery else None,
        autologin_error_accounts=recovery.errors if recovery else None,
        missing_signin_credentials_accounts=recovery.missing_credentials if recovery else None,
        grok_reauth_required_accounts=grok.reauth,
        grok_renewing_accounts=grok.renewing,
        grok_retry_accounts=grok.retry,
        grok_unsupported_models=grok_unsupported_models,
        grok_quotas=grok_quotas,
        expired_subscription_accounts=expired,
        capacity_credits_primary=primary,
        capacity_credits_secondary=secondary,
        capacity_credits_monthly=monthly,
    )
