"""Immutable account snapshots keyed by provider and opaque account identity.

Every snapshot belongs to exactly one provider. Two providers that share an
identity family (Gemini and Antigravity behind one Google account) still own
two separate snapshots -- transitions on one snapshot never touch the other,
because account state is scoped to the provider key plus an opaque account key,
never to the identity family.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from app.modules.account_providers.descriptors import ActivationProgram, ProviderDescriptor
from app.modules.account_providers.errors import InvalidAccountIdentityError, UnsupportedActivationProgramError
from app.modules.account_providers.states import (
    ProviderAccountState,
    ProviderActivationState,
    transition_account_state,
    transition_activation_state,
)


@dataclass(frozen=True, slots=True)
class ProviderAccountSnapshot:
    """State of one account on one provider, plus its per-program activations.

    `account_key` is an opaque provider-side identifier (a stable external
    account id, never a credential). Tokens and secrets have no field on this
    model.
    """

    provider: ProviderDescriptor
    account_key: str
    state: ProviderAccountState
    activations: tuple[tuple[ActivationProgram, ProviderActivationState], ...] = ()

    def __post_init__(self) -> None:
        if not self.account_key:
            raise InvalidAccountIdentityError(self.provider.key.value)
        for program, _state in self.activations:
            if program not in self.provider.activation_programs:
                raise UnsupportedActivationProgramError(self.provider.key.value, program.value)

    @property
    def identity(self) -> tuple[str, str]:
        """Opaque isolation key: provider key plus account key; family is never part of it."""

        return (self.provider.key.value, self.account_key)

    def activation(self, program: ActivationProgram) -> ProviderActivationState:
        """Activation state of `program`, or NOT_ACTIVATED when the account has no record yet."""

        if program not in self.provider.activation_programs:
            raise UnsupportedActivationProgramError(self.provider.key.value, program.value)
        for declared_program, state in self.activations:
            if declared_program is program:
                return state
        return ProviderActivationState.NOT_ACTIVATED

    def with_state(self, target: ProviderAccountState) -> ProviderAccountSnapshot:
        """Return a new snapshot with the lifecycle state moved to `target`."""

        return replace(self, state=transition_account_state(self.state, target))

    def with_activation(self, program: ActivationProgram, target: ProviderActivationState) -> ProviderAccountSnapshot:
        """Return a new snapshot with `program` moved to `target`, leaving other programs alone."""

        next_state = transition_activation_state(self.activation(program), target)
        updated = {declared_program: state for declared_program, state in self.activations}
        updated[program] = next_state
        return replace(
            self,
            activations=tuple(sorted(updated.items(), key=lambda item: item[0].value)),
        )
