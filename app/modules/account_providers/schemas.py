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
    they are never logged, echoed, or carried by any response.
    """

    provider: str = Field(min_length=1, max_length=64)
    account_key: str = Field(min_length=1, max_length=512)
    access_token: str = Field(min_length=1, max_length=_TOKEN_FIELD_MAX_LENGTH)
    refresh_token: str = Field(min_length=1, max_length=_TOKEN_FIELD_MAX_LENGTH)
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
