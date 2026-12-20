"""Dashboard API schemas for the provider account store surface.

Request and response models carry identity, metadata, lifecycle state and
timestamps only. Credential values appear on the onboard request alone and
are forwarded verbatim to the onboarding service; no response schema has a
token field, so no plaintext token -- and no stored ciphertext -- can ever
be rendered by this surface. Validation failures answer the generic
dashboard ``validation_error`` envelope, which never echoes field values.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator

from app.modules.account_providers.antigravity_activation import AntigravityActivationOutcome
from app.modules.account_providers.antigravity_promo import AntigravityPromoOutcome
from app.modules.account_providers.states import ProviderAccountState, ProviderActivationState
from app.modules.shared.schemas import DashboardModel

_TOKEN_FIELD_MAX_LENGTH = 64 * 1024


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


class ProviderAccountsResponse(DashboardModel):
    accounts: list[ProviderAccountView] = Field(default_factory=list)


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
    identity and lifecycle view is returned -- never a token, a device code,
    or provider response text.
    """

    status: Literal["pending", "success", "expired", "denied", "error"]
    error_message: str | None = None
    interval_seconds: int | None = None
    expires_in_seconds: int | None = None
    account: ProviderAccountView | None = None
    created: bool | None = None
    previous_state: ProviderAccountState | None = None


class CopilotDeviceStartRequest(DashboardModel):
    """One operator Copilot device-onboarding start request.

    The operator supplies the stable opaque account key the account will be
    stored under; no request field names an identity subject. The account key
    is never a credential and is never derived from anything the flow sees.
    """

    account_key: str = Field(min_length=1, max_length=512)

    @field_validator("account_key")
    @classmethod
    def _account_key_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("account key must not be blank")
        return value


class CopilotDeviceStartResponse(DashboardModel):
    """The offer of one started Copilot device flow.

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


class CopilotDevicePollRequest(DashboardModel):
    """One poll/status request for a started Copilot device flow."""

    flow_id: str = Field(min_length=1, max_length=128)

    @field_validator("flow_id")
    @classmethod
    def _flow_id_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("flow id must not be blank")
        return value


class CopilotDeviceStatusResponse(DashboardModel):
    """Outcome of one Copilot device-flow poll.

    While pending, only the poll-interval hint, the remaining lifetime and a
    fixed safe transport hint are reported. Terminal `expired`, `denied` and
    `error` carry a fixed safe message. On success the onboarded account's
    identity and lifecycle view is returned -- never the durable GitHub
    token, the device code, or provider response text. The Copilot session
    token itself has no field on this model; only its safe metadata (the
    expiry instant and the refresh hint) is rendered.
    """

    status: Literal["pending", "success", "expired", "denied", "error"]
    error_message: str | None = None
    interval_seconds: int | None = None
    expires_in_seconds: int | None = None
    account: ProviderAccountView | None = None
    created: bool | None = None
    previous_state: ProviderAccountState | None = None
    session_expires_at: datetime | None = None
    session_refresh_in_seconds: int | None = None


class ProviderAccountPromoCompleteRequest(DashboardModel):
    """One operator promo-completion request for a single Antigravity account.

    `confirmed` must be an explicit `true`: the body is the operator's typed
    attestation that they verified the Google One AI membership in Google's
    official UI on exactly this account. The operator identity itself never
    comes from the body -- it is taken from the authenticated dashboard
    principal -- and the optional campaign reference is echoed on the result
    only. The model carries no credential, payment or upstream field.
    """

    confirmed: bool = False
    campaign_reference: str | None = Field(default=None, max_length=256)


class ProviderAccountPromoResponse(DashboardModel):
    """Outcome of one promo start or complete step on the operator surface.

    Renders the typed outcome, the idempotence fact and the safe external
    references only: the official plans URL when a start issued it, the
    echoed campaign reference, the allowlisted denial reason and the catalog
    size. Deliberately has no project id, tier, verdict, credential, raw
    upstream or payment field, so none of those can enter a response body.
    """

    outcome: AntigravityPromoOutcome
    changed: bool
    plans_url: str | None = None
    campaign_reference: str | None = None
    denial_reason: str | None = None
    catalog_model_count: int = 0


class ProviderAccountActivationResponse(DashboardModel):
    """Outcome of one operator account-activation request.

    Renders the typed activation outcome, the idempotence fact, the
    allowlisted denial reason and the catalog size only. Deliberately has no
    project id, tier, verdict, credential or raw upstream field, so none of
    those can enter a response body.
    """

    outcome: AntigravityActivationOutcome
    changed: bool
    denial_reason: str | None = None
    catalog_model_count: int = 0


class CursorPlanUsageView(DashboardModel):
    """Safe public plan-usage facts of one Cursor account (amounts in cents).

    Carries declared numeric fields only; upstream text and any raw payload
    have no field on this model and cannot enter a response.
    """

    total_spend_cents: int | None = None
    included_spend_cents: int | None = None
    bonus_spend_cents: int | None = None
    remaining_cents: int | None = None
    limit_cents: int | None = None
    auto_percent_used: float | None = None
    api_percent_used: float | None = None
    total_percent_used: float | None = None


class CursorSpendLimitUsageView(DashboardModel):
    """Safe public spend-limit facts of one Cursor account (amounts in cents)."""

    total_spend_cents: int | None = None
    pooled_limit_cents: int | None = None
    pooled_used_cents: int | None = None
    pooled_remaining_cents: int | None = None
    individual_limit_cents: int | None = None
    individual_used_cents: int | None = None
    individual_remaining_cents: int | None = None


class CursorAccountUsageView(DashboardModel):
    """Safe public usage proof fetched during one Cursor onboarding.

    Billing-cycle bounds are the upstream unix milliseconds; plan and
    spend-limit facts are the declared numeric blocks only.
    """

    billing_cycle_start_ms: int | None = None
    billing_cycle_end_ms: int | None = None
    enabled: bool | None = None
    plan_usage: CursorPlanUsageView
    spend_limit_usage: CursorSpendLimitUsageView | None = None


class CursorAccountOnboardRequest(DashboardModel):
    """One operator Cursor onboarding request.

    The operator supplies the Cursor user API key and a stable, operator-
    chosen opaque account key; no request field names an identity subject.
    The API key exists only to be handed to the exchange client; it is never
    logged, echoed, or carried by any response or audit detail.
    """

    api_key: str = Field(min_length=1, max_length=_TOKEN_FIELD_MAX_LENGTH)
    account_key: str = Field(min_length=1, max_length=512)

    @field_validator("api_key", "account_key")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("value must not be blank")
        return value


class CursorAccountOnboardResponse(DashboardModel):
    """Outcome of one Cursor onboarding: the stored view, lifecycle facts,
    and the safe usage proof. Deliberately has no API-key or token field, and
    no raw upstream payload field."""

    account: ProviderAccountView
    created: bool
    previous_state: ProviderAccountState | None = None
    usage: CursorAccountUsageView
