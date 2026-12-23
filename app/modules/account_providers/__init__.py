"""Account-provider framework: typed providers, capabilities and lifecycle states.

Pure domain layer -- no routes, no persistence, no upstream calls. The existing
OpenAI Codex pool and the roadmap providers (Grok, Cursor, Gemini, Antigravity,
GitHub Copilot) are declared as separate providers; account lifecycle and
activation programs are independent per-provider state machines; the registry
is immutable and carries no secrets.
"""

from __future__ import annotations

from app.modules.account_providers.accounts import ProviderAccountSnapshot
from app.modules.account_providers.descriptors import (
    DECLARED_PROVIDERS,
    ActivationProgram,
    ProviderCapability,
    ProviderDescriptor,
    ProviderIdentityFamily,
    ProviderKey,
)
from app.modules.account_providers.errors import (
    AccountProviderError,
    DuplicateProviderError,
    InvalidAccountIdentityError,
    ProviderStateTransitionError,
    UnknownProviderError,
    UnsupportedActivationProgramError,
)
from app.modules.account_providers.registry import DEFAULT_REGISTRY, ProviderRegistry, build_registry
from app.modules.account_providers.states import (
    ACCOUNT_STATE_TRANSITIONS,
    ACTIVATION_STATE_TRANSITIONS,
    ProviderAccountState,
    ProviderActivationState,
    transition_account_state,
    transition_activation_state,
)

__all__ = [
    "ACCOUNT_STATE_TRANSITIONS",
    "ACTIVATION_STATE_TRANSITIONS",
    "AccountProviderError",
    "ActivationProgram",
    "DECLARED_PROVIDERS",
    "DEFAULT_REGISTRY",
    "DuplicateProviderError",
    "InvalidAccountIdentityError",
    "ProviderAccountSnapshot",
    "ProviderAccountState",
    "ProviderActivationState",
    "ProviderCapability",
    "ProviderDescriptor",
    "ProviderIdentityFamily",
    "ProviderKey",
    "ProviderRegistry",
    "ProviderStateTransitionError",
    "UnknownProviderError",
    "UnsupportedActivationProgramError",
    "build_registry",
    "transition_account_state",
    "transition_activation_state",
]
