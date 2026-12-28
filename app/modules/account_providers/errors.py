"""Safe error surface for the account-provider framework.

Messages carry only provider keys, activation-program keys and state names.
Credentials, tokens and request contents never appear in framework errors.
"""

from __future__ import annotations


class AccountProviderError(Exception):
    """Base class for every account-provider framework error."""


class UnknownProviderError(AccountProviderError):
    """Raised when a provider key has no descriptor in the registry."""

    def __init__(self, provider_key: str) -> None:
        self.provider_key = provider_key
        super().__init__(f"unknown account provider: {provider_key!r}")


class DuplicateProviderError(AccountProviderError):
    """Raised when a registry is built with two descriptors for one key."""

    def __init__(self, provider_key: str) -> None:
        self.provider_key = provider_key
        super().__init__(f"duplicate account provider descriptor: {provider_key!r}")


class UnsupportedActivationProgramError(AccountProviderError):
    """Raised when a program is used with a provider that does not declare it."""

    def __init__(self, provider_key: str, program: str) -> None:
        self.provider_key = provider_key
        self.program = program
        super().__init__(f"provider {provider_key!r} does not declare activation program {program!r}")


class InvalidAccountIdentityError(AccountProviderError):
    """Raised when an account snapshot is built without an opaque account identifier."""

    def __init__(self, provider_key: str) -> None:
        self.provider_key = provider_key
        super().__init__(f"provider {provider_key!r} account snapshot requires a non-empty account key")


class CursorIdentityConflictError(AccountProviderError):
    def __init__(self) -> None:
        super().__init__("Cursor account ownership conflicts with an existing or reserved identity")


class ProviderStateTransitionError(AccountProviderError):
    """Raised when a lifecycle or activation move is outside the declared transition graph."""

    def __init__(self, current: str, target: str) -> None:
        self.current = current
        self.target = target
        super().__init__(f"state cannot move from {current!r} to {target!r}")
