"""Persistence for activation programs: durable rows behind the activation axis.

Store-only seam between the immutable account-provider domain and the
database: one row per (provider key, account key, program), always scoped to
an existing `provider_accounts` row through the composite foreign key.
Activation never reads or writes the parent account's lifecycle state and no
upstream activation call exists here -- starting an upstream promo, revoking
it upstream, or routing by activation state is a later integration change.

The frozen activation graph lives in `states`; this module enforces it at the
single write path: a same-state request is an idempotent no-op that writes
nothing, an undeclared move raises before any write, and a missing record is
the declared implicit `not_activated` state -- the graph's entry state -- so
the first declared move creates the row. Reads fail closed: a row whose
stored value no longer maps onto the declared states raises a safe
`AccountProviderError` naming only the keys and the stored value.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ProviderAccount, ProviderActivation
from app.modules.account_providers.descriptors import ActivationProgram, ProviderKey
from app.modules.account_providers.errors import (
    AccountProviderError,
    UnsupportedActivationProgramError,
)
from app.modules.account_providers.registry import DEFAULT_REGISTRY, ProviderRegistry
from app.modules.account_providers.states import ProviderActivationState, transition_activation_state


@dataclass(frozen=True, slots=True)
class ProviderActivationStateChange:
    """Outcome of one activation write, in domain terms.

    `current` carries the state the record moved from -- the implicit
    `not_activated` when no row existed. An idempotent same-state request
    reports `changed=False` with equal states and writes nothing, so a record
    whose first declared move never happened stays absent instead of holding a
    redundant `not_activated` row.
    """

    current: ProviderActivationState
    target: ProviderActivationState
    changed: bool


_PROGRAM_NAME_LENGTH: Final[int] = 64


class ProviderActivationRepository:
    """Get/list/set_state over provider activation rows, domain-mapped.

    Only declared providers and, per provider, only declared activation
    programs can enter or leave the store: an unknown provider key raises
    `UnknownProviderError`, and a program the provider does not declare --
    for example the Antigravity promo on Gemini -- raises
    `UnsupportedActivationProgramError` before any read or write.
    """

    def __init__(
        self,
        session: AsyncSession,
        *,
        registry: ProviderRegistry = DEFAULT_REGISTRY,
    ) -> None:
        self._session = session
        self._registry = registry

    async def get(
        self,
        provider_key: ProviderKey | str,
        account_key: str,
        program: ActivationProgram | str,
    ) -> ProviderActivationState:
        """The stored activation state of one (provider, account, program).

        An identity with no record answers the implicit
        `ProviderActivationState.NOT_ACTIVATED`, matching the domain snapshot
        default; a record carrying an undeclared stored value fails closed.
        """

        state = await self._stored_state(provider_key, account_key, program)
        return state if state is not None else ProviderActivationState.NOT_ACTIVATED

    async def list(
        self,
        provider_key: ProviderKey | str | None = None,
        *,
        account_key: str | None = None,
    ) -> Sequence[ProviderActivation]:
        """Stored activation rows ordered by identity, optionally scoped.

        `provider_key` narrows to one provider's programs, `account_key` to one
        account's programs across providers; combined they address exactly one
        stored account. Every returned row maps onto a declared state or the
        listing fails closed.
        """

        stmt = select(ProviderActivation).order_by(
            ProviderActivation.provider_key.asc(),
            ProviderActivation.account_key.asc(),
            ProviderActivation.program.asc(),
        )
        if provider_key is not None:
            stmt = stmt.where(ProviderActivation.provider_key == self._resolve_provider_key(provider_key))
        if account_key is not None:
            stmt = stmt.where(ProviderActivation.account_key == account_key)
        rows = (await self._session.execute(stmt)).scalars().all()
        for row in rows:
            self._declared_state(row)
        return rows

    async def set_state(
        self,
        provider_key: ProviderKey | str,
        account_key: str,
        program: ActivationProgram | str,
        target: ProviderActivationState,
    ) -> ProviderActivationStateChange:
        """Move one (provider, account, program) record to `target`.

        The declared graph (`states.ACTIVATION_STATE_TRANSITIONS`) is the only
        enforcer: a same-state request writes nothing and reports
        `changed=False`, an undeclared move raises
        `ProviderStateTransitionError` before any write, and the first
        declared move away from the implicit `not_activated` inserts the row.
        The parent account row must exist -- the composite foreign key already
        refuses a dangling activation, and the explicit check up front keeps
        the refusal a safe framework error instead of a driver integrity
        error. The write touches the activation row alone -- the parent
        account's lifecycle state, credentials and metadata stay exactly as
        stored -- and commits and refreshes before returning, so a caller
        reusing the session reads the applied state. Errors carry only
        provider keys, account keys, program keys and state names.
        """

        provider_value = self._resolve_provider_key(provider_key)
        program_value = self._resolve_program(provider_value, program)
        parent = await self._session.get(ProviderAccount, (provider_value, account_key))
        if parent is None:
            raise AccountProviderError(
                f"provider account {provider_value!r}/{account_key!r} has no stored record; "
                "activation programs require an existing account"
            )
        stored = await self._stored_state(provider_value, account_key, program_value)
        current = stored if stored is not None else ProviderActivationState.NOT_ACTIVATED
        if current is target:
            return ProviderActivationStateChange(current=current, target=target, changed=False)
        transition_activation_state(current, target)
        row = await self._session.get(ProviderActivation, (provider_value, account_key, program_value))
        if row is None:
            row = ProviderActivation(
                provider_key=provider_value,
                account_key=account_key,
                program=program_value,
                state=target.value,
            )
            self._session.add(row)
        else:
            row.state = target.value
        await self._session.commit()
        await self._session.refresh(row)
        return ProviderActivationStateChange(current=current, target=target, changed=True)

    def to_state(self, row: ProviderActivation) -> ProviderActivationState:
        """Map a stored row onto its declared domain activation state."""

        self._resolve_provider_key(row.provider_key)
        self._resolve_program(row.provider_key, row.program)
        return self._declared_state(row)

    async def _stored_state(
        self,
        provider_key: ProviderKey | str,
        account_key: str,
        program: ActivationProgram | str,
    ) -> ProviderActivationState | None:
        provider_value = self._resolve_provider_key(provider_key)
        program_value = self._resolve_program(provider_value, program)
        if len(program_value) > _PROGRAM_NAME_LENGTH:
            raise AccountProviderError(f"activation program key {program_value!r} exceeds the stored program key bound")
        row = await self._session.get(ProviderActivation, (provider_value, account_key, program_value))
        if row is None:
            return None
        return self._declared_state(row)

    def _resolve_provider_key(self, provider_key: ProviderKey | str) -> str:
        return self._registry.get(provider_key).key.value

    def _resolve_program(self, provider_value: str, program: ActivationProgram | str) -> str:
        program_key = program.value if isinstance(program, ActivationProgram) else program
        descriptor = self._registry.get(provider_value)
        for declared in descriptor.activation_programs:
            if declared.value == program_key:
                return program_key
        raise UnsupportedActivationProgramError(provider_value, program_key)

    def _declared_state(self, row: ProviderActivation) -> ProviderActivationState:
        try:
            return ProviderActivationState(row.state)
        except ValueError:
            raise AccountProviderError(
                f"provider activation row {row.provider_key!r}/{row.account_key!r}/{row.program!r} "
                f"carries an undeclared activation state {row.state!r}"
            ) from None
