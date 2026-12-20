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

from app.modules.account_providers.states import ProviderAccountState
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
