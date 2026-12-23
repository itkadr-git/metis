"""Lifecycle and activation state machines for provider accounts.

Two independent axes:

- Account lifecycle: one per (provider, account), a small durable graph.
  Runtime health signals (rate limits, quota) stay with the existing account
  selection machinery; this graph tracks the durable provider-side facts.
- Activation programs: one per (provider, account, program), for example the
  Antigravity promo. Activation never reads or writes the lifecycle axis, so
  activating or revoking a promo neither pauses nor unpauses an account, and
  pausing or banning an account leaves its activation records untouched.

Both graphs are frozen mappings and transitions are pure functions.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum, unique
from typing import Final

from app.modules.account_providers.errors import ProviderStateTransitionError


@unique
class ProviderAccountState(str, Enum):
    """Durable lifecycle state of one account on one provider."""

    ACTIVE = "active"
    PAUSED = "paused"
    REAUTH_REQUIRED = "reauth_required"
    BANNED = "banned"
    RETIRED = "retired"


@unique
class ProviderActivationState(str, Enum):
    """Activation state of one program on one account."""

    NOT_ACTIVATED = "not_activated"
    PENDING = "pending"
    ACTIVATED = "activated"
    FAILED = "failed"
    REVOKED = "revoked"


ACCOUNT_STATE_TRANSITIONS: Final[Mapping[ProviderAccountState, frozenset[ProviderAccountState]]] = {
    ProviderAccountState.ACTIVE: frozenset(
        {
            ProviderAccountState.PAUSED,
            ProviderAccountState.REAUTH_REQUIRED,
            ProviderAccountState.BANNED,
            ProviderAccountState.RETIRED,
        }
    ),
    ProviderAccountState.PAUSED: frozenset(
        {ProviderAccountState.ACTIVE, ProviderAccountState.BANNED, ProviderAccountState.RETIRED}
    ),
    ProviderAccountState.REAUTH_REQUIRED: frozenset(
        {
            ProviderAccountState.ACTIVE,
            ProviderAccountState.PAUSED,
            ProviderAccountState.BANNED,
            ProviderAccountState.RETIRED,
        }
    ),
    ProviderAccountState.BANNED: frozenset({ProviderAccountState.RETIRED}),
    ProviderAccountState.RETIRED: frozenset(),
}

ACTIVATION_STATE_TRANSITIONS: Final[Mapping[ProviderActivationState, frozenset[ProviderActivationState]]] = {
    ProviderActivationState.NOT_ACTIVATED: frozenset(
        {
            ProviderActivationState.PENDING,
            ProviderActivationState.ACTIVATED,
            ProviderActivationState.FAILED,
        }
    ),
    ProviderActivationState.PENDING: frozenset({ProviderActivationState.ACTIVATED, ProviderActivationState.FAILED}),
    ProviderActivationState.FAILED: frozenset(
        {
            ProviderActivationState.NOT_ACTIVATED,
            ProviderActivationState.PENDING,
            ProviderActivationState.ACTIVATED,
        }
    ),
    ProviderActivationState.ACTIVATED: frozenset({ProviderActivationState.REVOKED}),
    ProviderActivationState.REVOKED: frozenset(
        {ProviderActivationState.NOT_ACTIVATED, ProviderActivationState.PENDING}
    ),
}


def transition_account_state(current: ProviderAccountState, target: ProviderAccountState) -> ProviderAccountState:
    """Return `target` when the lifecycle move is declared, else raise."""

    if target not in ACCOUNT_STATE_TRANSITIONS[current]:
        raise ProviderStateTransitionError(current.value, target.value)
    return target


def transition_activation_state(
    current: ProviderActivationState, target: ProviderActivationState
) -> ProviderActivationState:
    """Return `target` when the activation move is declared, else raise."""

    if target not in ACTIVATION_STATE_TRANSITIONS[current]:
        raise ProviderStateTransitionError(current.value, target.value)
    return target
