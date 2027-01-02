"""Dashboard API schemas for the provider account store surface.

Account views carry identity, metadata, lifecycle, timestamps and subscription
setup facts. Credential values appear on the onboard request alone and
are forwarded verbatim to the onboarding service; no response schema has a
token field, so no plaintext token -- and no stored ciphertext -- can ever
be rendered by this surface. Validation failures answer the generic
dashboard ``validation_error`` envelope, which never echoes field values.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator

from app.modules.account_providers.gemini_web_profiles import WebSessionState
from app.modules.account_providers.states import ProviderAccountState, ProviderActivationState
from app.modules.shared.schemas import DashboardModel

_TOKEN_FIELD_MAX_LENGTH = 64 * 1024


class GrokCatalogSyncRequest(DashboardModel):
    account_key: str = Field(min_length=1, max_length=512, pattern=r"\S")


class GrokCatalogPreviewRequest(GrokCatalogSyncRequest, extra="forbid"):
    source_id: str | None = Field(default=None, min_length=1, max_length=255, pattern=r"\S")


class GrokCatalogApplyRequest(GrokCatalogSyncRequest, extra="forbid"):
    source_id: str = Field(min_length=1, max_length=255, pattern=r"\S")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class GrokSourceCandidate(DashboardModel):
    id: str
    name: str
    is_enabled: bool
    compatible: bool


type GrokPreviewStatus = Literal[
    "ready",
    "choose_source",
    "source_missing",
    "source_disabled",
    "source_invalid",
    "model_conflict",
    "account_inactive",
    "reauth_required",
    "catalog_unavailable",
    "syncing",
    "superseded",
    "setup_failed",
]


class GrokCatalogPreview(DashboardModel):
    status: GrokPreviewStatus
    action: Literal["create", "reuse", "adopt"] | None = None
    revision: str | None = None
    source_id: str | None = None
    current_source_id: str | None = None
    candidates: list[GrokSourceCandidate] = Field(default_factory=list)
    added_models: list[str] = Field(default_factory=list)
    retained_models: list[str] = Field(default_factory=list)
    disabled_models: list[str] = Field(default_factory=list)
    unconfirmed_models: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)


type GrokSetupStatus = Literal[
    "not_synced",
    "syncing",
    "configured",
    "catalog_unavailable",
    "account_inactive",
    "reauth_required",
    "source_disabled",
    "review_required",
    "setup_failed",
    "superseded",
]


class GrokQuotaObservation(DashboardModel):
    plan: str | None = None
    previous_plan: str | None = Field(default=None, exclude_if=lambda value: value is None)
    usage_percent: float | None = None
    used_percent: float | None = None
    period_end: str | None = None
    billing_period_end: str | None = None
    partial: bool = False
    failed_windows: list[str] = Field(default_factory=list)
    observed_at: datetime
    weekly_observed_at: datetime | None = None
    monthly_observed_at: datetime | None = None
    historical: bool = Field(default=False, exclude_if=lambda value: not value)


class GrokBillingObservation(GrokQuotaObservation):
    monthly_limit_cents: float | None = None
    used_cents: float | None = None
    period_start: str | None = None
    billing_period_start: str | None = None
    prepaid_balance: float | None = None
    on_demand_cap: float | None = None
    on_demand_used: float | None = None


class CursorSourceSetup(DashboardModel):
    status: Literal[
        "configured", "account_inactive", "reauth_required", "source_disabled", "not_synced", "review_required"
    ]
    source_id: str | None = None
    models: list[str] = Field(default_factory=list)
    last_success_at: datetime | None = None


type GrokAccessRecovery = Literal["renewing", "retry", "rejected", "unconfirmed", "exhausted"]


class GrokSourceSetup(DashboardModel):
    status: GrokSetupStatus
    access_recovery: GrokAccessRecovery | None = Field(default=None, exclude_if=lambda value: value is None)
    retry_not_before: datetime | None = Field(default=None, exclude_if=lambda value: value is None)
    source_id: str | None = None
    models: list[str] = Field(default_factory=list)
    last_success_at: datetime | None = None
    billing: GrokBillingObservation | None = Field(default=None, exclude_if=lambda value: value is None)


class GrokProbeRequest(GrokCatalogSyncRequest, extra="forbid"):
    api_key_id: str = Field(min_length=1, max_length=255, pattern=r"\S")
    model: str = Field(min_length=1, max_length=255, pattern=r"\S")
    confirmed: Literal[True]

    @field_validator("confirmed", mode="before")
    @classmethod
    def _require_confirmation(cls, value: object) -> object:
        if value is not True:
            raise ValueError("Explicit confirmation is required")
        return value


class GrokProbeResponse(DashboardModel):
    outcome: Literal["success", "incomplete", "error"]
    probe_id: str
    started_at: datetime
    completed_at: datetime
    public_model: str
    actual_model: str
    billing: GrokBillingObservation | None = Field(default=None, exclude_if=lambda value: value is None)
    upstream_response_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    error_code: str | None = Field(default=None, exclude_if=lambda value: value is None)


type GeminiSetupStatus = Literal[
    "grant_rejected",
    "project_denied",
    "configured",
    "not_configured",
    "account_inactive",
    "reauth_required",
    "source_disabled",
    "not_synced",
    "review_required",
]


class GeminiSourceSetup(DashboardModel):
    label: str
    billing: Literal["free_tier", "paid_api"]
    status: GeminiSetupStatus
    models: list[str] = Field(default_factory=list)
    can_reconnect: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)
    refresh_ref: str | None = Field(default=None, repr=False, exclude_if=lambda value: value is None)


class ProviderAccountView(DashboardModel):
    """One stored provider account: identity, metadata, lifecycle, timestamps.

    Deliberately has no credential field: responses render the store row's
    identity and lifecycle facts only.
    """

    provider: str
    account_key: str
    state: ProviderAccountState
    email: str | None = None
    display_name: str | None = None
    identity_subject: str | None = None
    last_refresh: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    source_setup: GrokSourceSetup | CursorSourceSetup | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    gemini_setup: GeminiSourceSetup | None = Field(default=None, exclude_if=lambda value: value is None)
    provider_account_ref: str | None = Field(default=None, exclude_if=lambda value: value is None)


class GeminiWebProfileView(DashboardModel):
    number: int
    email: str
    imported_at: datetime
    status: Literal["unverified"] | WebSessionState = "unverified"


class GeminiWebProfilesResponse(DashboardModel):
    profiles: list[GeminiWebProfileView]
    sessions_enabled: bool | None = Field(default=None, exclude_if=lambda value: value is None)


class ProviderAccountsResponse(DashboardModel):
    accounts: list[ProviderAccountView] = Field(default_factory=list)
    gemini_onboarding: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)


class ProviderAccountOnboardRequest(DashboardModel):
    """One operator onboarding request for a single provider account.

    The token fields exist only to hand the credential values to the
    onboarding service, which encrypts them at the repository write path;
    they are never logged, echoed, or carried by any response. The refresh
    token is optional in the body: the onboarding service applies the
    provider's typed credential profile, refusing an absent value exactly
    on a profile-required provider and refusing a present-but-blank value
    for every provider.
    """

    provider: str = Field(min_length=1, max_length=64)
    account_key: str = Field(min_length=1, max_length=512)
    access_token: str = Field(min_length=1, max_length=_TOKEN_FIELD_MAX_LENGTH)
    refresh_token: str | None = Field(default=None, max_length=_TOKEN_FIELD_MAX_LENGTH)
    id_token: str | None = Field(default=None, max_length=_TOKEN_FIELD_MAX_LENGTH)
    email: str | None = Field(default=None, max_length=320)
    display_name: str | None = Field(default=None, max_length=256)
    identity_subject: str | None = Field(default=None, max_length=512)

    @field_validator("account_key")
    @classmethod
    def _account_key_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("account key must not be blank")
        return value


class ProviderAccountOnboardResponse(DashboardModel):
    """Outcome of one onboarding call: the stored view plus lifecycle facts."""

    account: ProviderAccountView
    created: bool
    previous_state: ProviderAccountState | None = None


class CursorAccountOnboardRequest(DashboardModel, extra="forbid", validate_by_name=False):
    account_key: str | None = Field(default=None, min_length=1, max_length=512, pattern=r"\S")
    api_key: str = Field(min_length=1, max_length=_TOKEN_FIELD_MAX_LENGTH, pattern=r"\S", repr=False)

    @field_validator("account_key")
    @classmethod
    def _no_explicit_null(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("omit accountKey for automatic identification")
        return value


class CursorPlanUsageView(DashboardModel, from_attributes=True):
    total_spend: int | None
    included_spend: int | None
    bonus_spend: int | None
    remaining: int | None
    limit: int | None
    remaining_bonus: bool | None
    auto_percent_used: float | None
    api_percent_used: float | None
    total_percent_used: float | None


class CursorSpendLimitUsageView(DashboardModel, from_attributes=True):
    total_spend: int | None
    pooled_limit: int | None
    pooled_used: int | None
    pooled_remaining: int | None
    individual_limit: int | None
    individual_used: int | None
    individual_remaining: int | None


class CursorUsageView(DashboardModel, from_attributes=True):
    billing_cycle_start_ms: int | None
    billing_cycle_end_ms: int | None
    enabled: bool | None
    plan_usage: CursorPlanUsageView
    spend_limit_usage: CursorSpendLimitUsageView | None


class CursorAccountOnboardResponse(ProviderAccountOnboardResponse):
    usage: CursorUsageView


class CursorLoginStartRequest(DashboardModel, extra="forbid"):
    pass


class CursorLoginStartResponse(DashboardModel):
    flow_id: str = Field(repr=False)
    verification_url: str = Field(repr=False)
    interval_seconds: int
    expires_in_seconds: int


class CursorLoginRequest(DashboardModel, extra="forbid", validate_by_name=False):
    flow_id: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$", repr=False)


class CursorLoginPending(DashboardModel):
    status: Literal["pending"] = "pending"


class CursorLoginSuccess(DashboardModel):
    status: Literal["success"] = "success"
    result: CursorAccountOnboardResponse


class CursorLoginCancelled(DashboardModel):
    status: Literal["cancelled"] = "cancelled"


class ProviderAccountDeleteResponse(DashboardModel):
    """Explicit, idempotent delete outcome for one (provider, account key)."""

    provider: str
    account_key: str
    status: Literal["deleted", "absent"]
    removed: bool


class ProviderAccountStateRequest(DashboardModel):
    """One operator lifecycle transition request for a single provider account.

    Carries the target lifecycle state only. The model has no credential
    field, so a state change can neither receive nor overwrite stored
    tokens; the declared transition graph decides whether the move happens.
    """

    state: ProviderAccountState


class ProviderAccountStateResponse(DashboardModel):
    """Outcome of one lifecycle transition request: the stored view plus
    transition facts. `changed` is `False` for an idempotent same-state
    request, where `previous_state` equals the rendered account's state."""

    account: ProviderAccountView
    previous_state: ProviderAccountState
    changed: bool


class ProviderActivationView(DashboardModel):
    provider: str
    account_key: str
    program: str
    state: ProviderActivationState
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ProviderActivationsResponse(DashboardModel):
    activations: list[ProviderActivationView] = Field(default_factory=list)


class GrokDeviceStartResponse(DashboardModel):
    """The offer of one started Grok device flow.

    Carries the operator-facing RFC 8628 facts only: where to authorize, the
    code to enter, how fast the dashboard may poll and how long the offer
    lives. The opaque flow id addresses subsequent polls; the device code
    stays server-side and appears on no response.
    """

    flow_id: str
    verification_url: str
    user_code: str
    interval_seconds: int
    expires_in_seconds: int


class GrokDevicePollRequest(DashboardModel):
    """One poll/status request for a started Grok device flow."""

    flow_id: str = Field(min_length=1, max_length=128)

    @field_validator("flow_id")
    @classmethod
    def _flow_id_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("flow id must not be blank")
        return value


class GrokDeviceStatusResponse(DashboardModel):
    """Outcome of one Grok device-flow poll.

    While pending, only the poll-interval hint, the remaining lifetime and a
    fixed safe transport hint are reported. Terminal `expired`, `denied` and
    `error` carry a fixed safe message. On success the onboarded account's
    identity, lifecycle view and separate catalog setup outcome are returned
    without credentials, device codes or provider error text.
    """

    status: Literal["pending", "success", "expired", "denied", "error"]
    error_message: str | None = None
    interval_seconds: int | None = None
    expires_in_seconds: int | None = None
    account: ProviderAccountView | None = None
    created: bool | None = None
    previous_state: ProviderAccountState | None = None
    source_setup: GrokSourceSetup | None = Field(default=None, exclude_if=lambda value: value is None)
