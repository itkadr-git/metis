from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Literal

from pydantic import ConfigDict, TypeAdapter, ValidationError, with_config

from app.core.clients.grok_billing import GrokBillingSnapshot, billing_period_stamp, merge_grok_billing_snapshots
from app.core.utils.time import to_utc_naive
from app.db.models import ProviderAccountBillingSnapshot, ProviderAccountModelSync
from app.modules.account_providers.schemas import GrokBillingObservation


@with_config(ConfigDict(allow_inf_nan=False))
@dataclass(frozen=True, slots=True)
class _StoredBilling(GrokBillingSnapshot):
    weekly_observed_at: datetime | None = None
    monthly_observed_at: datetime | None = None
    previous_plan: str | None = None


_STORED = TypeAdapter(_StoredBilling)
_PLANS = ("SuperGrok", "SuperGrok Heavy")


def _read(row: ProviderAccountBillingSnapshot | None) -> _StoredBilling | None:
    if row is None:
        return None
    try:
        saved = _STORED.validate_json(row.snapshot_json, strict=True)
    except ValidationError:
        return None

    def observed(window: Literal["weekly", "monthly"], retained: datetime | None) -> datetime | None:
        if window not in saved.failed_windows:
            return row.observed_at
        return to_utc_naive(retained) if retained is not None else None

    return replace(
        saved,
        weekly_observed_at=observed("weekly", saved.weekly_observed_at),
        monthly_observed_at=observed("monthly", saved.monthly_observed_at),
        plan=saved.plan if saved.plan in _PLANS else None,
        previous_plan=saved.previous_plan if saved.previous_plan in _PLANS else None,
        period_start=billing_period_stamp(saved.period_start),
        period_end=billing_period_stamp(saved.period_end),
        billing_period_start=billing_period_stamp(saved.billing_period_start),
        billing_period_end=billing_period_stamp(saved.billing_period_end),
        failed_windows=tuple(name for name in ("weekly", "monthly") if name in saved.failed_windows),
    )


def merged_billing_json(row: ProviderAccountBillingSnapshot | None, current: GrokBillingSnapshot) -> str:
    previous = _read(row)
    merged = merge_grok_billing_snapshots(previous, current)
    saved = _StoredBilling(**asdict(merged))
    if previous is not None:
        prior_plan = None
        if "monthly" in current.failed_windows:
            prior_plan = previous.previous_plan
        elif current.plan in _PLANS and previous.plan != current.plan:
            prior_plan = previous.plan
        saved = replace(
            saved,
            previous_plan=prior_plan,
            weekly_observed_at=previous.weekly_observed_at if "weekly" in current.failed_windows else None,
            monthly_observed_at=previous.monthly_observed_at if "monthly" in current.failed_windows else None,
        )
    return _STORED.dump_json(saved, exclude_none=True).decode()


def billing_view(
    row: ProviderAccountBillingSnapshot | None, last_refresh: datetime, sync: ProviderAccountModelSync | None
) -> GrokBillingObservation | None:
    if row is None or (saved := _read(row)) is None:
        return None
    historical = (
        row.grant_refreshed_at != last_refresh
        or sync is None
        or sync.last_success_at is None
        or sync.last_success_at > row.observed_at
        or sync.status != "configured"
    )
    return GrokBillingObservation(**asdict(saved), observed_at=row.observed_at, historical=historical)
