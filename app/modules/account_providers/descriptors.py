"""Typed provider descriptors: which upstream account providers exist and what they can do.

Declarations are code, not configuration: adding a provider is a release-time
change reviewed in OpenSpec, and runtime registration is deliberately absent.
Roadmap providers (Grok, Cursor, Gemini, Antigravity, GitHub Copilot) are typed
placeholders -- each is declared separately with the split the roadmap requires
(shared Google identity family, distinct provider keys) and with the narrowest
capability set known today. Each provider's own integration change refines its
descriptor. No descriptor performs upstream calls.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, unique
from typing import Final


@unique
class ProviderKey(str, Enum):
    """Stable identifier of an upstream account provider."""

    OPENAI_CODEX = "openai_codex"
    GEMINI = "gemini"
    ANTIGRAVITY = "antigravity"
    GROK = "grok"
    CURSOR = "cursor"
    GITHUB_COPILOT = "github_copilot"


@unique
class ProviderIdentityFamily(str, Enum):
    """Identity issuer an account's credentials come from.

    The family is descriptive metadata only. Account state is never keyed by
    family -- it is scoped to the provider key plus an opaque account identity
    (see `accounts`) -- which is what keeps Gemini usable when Antigravity on
    the same Google account is banned.
    """

    OPENAI = "openai"
    GOOGLE = "google"
    XAI = "xai"
    CURSOR = "cursor"
    GITHUB = "github"


@unique
class ProviderCapability(str, Enum):
    """What a provider's accounts can do for the proxy."""

    REQUEST_SERVING = "request_serving"
    USAGE_REPORTING = "usage_reporting"
    AUTH_TOKEN_REFRESH = "auth_token_refresh"


@unique
class ActivationProgram(str, Enum):
    """A provider-side program whose activation is tracked per account.

    Programs stay separate by design: one is not a step toward another, and
    each is activated on its own evidence. `ANTIGRAVITY_PROMO` tracks the
    Antigravity promo on a stored account; `ANTIGRAVITY_ACCOUNT_ACTIVATION`
    tracks the account-level activation proven by the Antigravity eligibility
    probes (see `app.modules.account_providers.antigravity_activation`).
    """

    ANTIGRAVITY_PROMO = "antigravity_promo"
    ANTIGRAVITY_ACCOUNT_ACTIVATION = "antigravity_account_activation"


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    """Immutable declaration of one upstream account provider.

    Fields carry identifiers and capability flags only; credentials, tokens
    and secrets have no place on the descriptor. The typed credential
    profile (`refresh_required`) declares whether the provider's
    upstream grant yields a refresh token: required by default, optional
    for the providers whose grant (Cursor API-key exchange, GitHub Copilot
    device flow) mints none.
    """

    key: ProviderKey
    display_name: str
    identity_family: ProviderIdentityFamily
    capabilities: frozenset[ProviderCapability]
    activation_programs: frozenset[ActivationProgram] = frozenset()
    refresh_required: bool = True


OPENAI_CODEX_PROVIDER: Final[ProviderDescriptor] = ProviderDescriptor(
    key=ProviderKey.OPENAI_CODEX,
    display_name="OpenAI Codex (ChatGPT)",
    identity_family=ProviderIdentityFamily.OPENAI,
    capabilities=frozenset(
        {
            ProviderCapability.REQUEST_SERVING,
            ProviderCapability.USAGE_REPORTING,
            ProviderCapability.AUTH_TOKEN_REFRESH,
        }
    ),
)

GEMINI_PROVIDER: Final[ProviderDescriptor] = ProviderDescriptor(
    key=ProviderKey.GEMINI,
    display_name="Google Gemini",
    identity_family=ProviderIdentityFamily.GOOGLE,
    capabilities=frozenset({ProviderCapability.REQUEST_SERVING, ProviderCapability.AUTH_TOKEN_REFRESH}),
)

ANTIGRAVITY_PROVIDER: Final[ProviderDescriptor] = ProviderDescriptor(
    key=ProviderKey.ANTIGRAVITY,
    display_name="Google Antigravity",
    identity_family=ProviderIdentityFamily.GOOGLE,
    capabilities=frozenset({ProviderCapability.REQUEST_SERVING, ProviderCapability.AUTH_TOKEN_REFRESH}),
    activation_programs=frozenset(
        {ActivationProgram.ANTIGRAVITY_PROMO, ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION}
    ),
)

GROK_PROVIDER: Final[ProviderDescriptor] = ProviderDescriptor(
    key=ProviderKey.GROK,
    display_name="Grok",
    identity_family=ProviderIdentityFamily.XAI,
    capabilities=frozenset({ProviderCapability.REQUEST_SERVING}),
)

CURSOR_PROVIDER: Final[ProviderDescriptor] = ProviderDescriptor(
    key=ProviderKey.CURSOR,
    display_name="Cursor",
    identity_family=ProviderIdentityFamily.CURSOR,
    capabilities=frozenset({ProviderCapability.REQUEST_SERVING}),
    # Two credential paths share the optional refresh profile: the
    # `exchange_user_api_key` trade mints no refresh token, while the
    # deep-control sign-in flow yields a durable one -- so an import
    # legitimately carries either.
    refresh_required=False,
)

GITHUB_COPILOT_PROVIDER: Final[ProviderDescriptor] = ProviderDescriptor(
    key=ProviderKey.GITHUB_COPILOT,
    display_name="GitHub Copilot",
    identity_family=ProviderIdentityFamily.GITHUB,
    capabilities=frozenset({ProviderCapability.REQUEST_SERVING}),
    # The device flow yields the durable `ghu_` user token; refresh fields
    # stay reserved for a future GitHub refresh behavior: profile-optional.
    refresh_required=False,
)

DECLARED_PROVIDERS: Final[tuple[ProviderDescriptor, ...]] = (
    OPENAI_CODEX_PROVIDER,
    GEMINI_PROVIDER,
    ANTIGRAVITY_PROVIDER,
    GROK_PROVIDER,
    CURSOR_PROVIDER,
    GITHUB_COPILOT_PROVIDER,
)
