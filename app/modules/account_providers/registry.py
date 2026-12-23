"""Immutable provider registry.

The default registry is built once from the declared descriptors at import
time. It exposes lookups only -- no registration, no mutation -- so callers
cannot grow a global mutable provider table, and tests can build their own
closed registries with `build_registry`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from types import MappingProxyType
from typing import Final

from app.modules.account_providers.descriptors import (
    DECLARED_PROVIDERS,
    ProviderDescriptor,
    ProviderIdentityFamily,
    ProviderKey,
)
from app.modules.account_providers.errors import DuplicateProviderError, UnknownProviderError


class ProviderRegistry:
    """Read-only lookup over provider descriptors."""

    __slots__ = ("_providers",)

    def __init__(self, descriptors: Sequence[ProviderDescriptor]) -> None:
        providers: dict[ProviderKey, ProviderDescriptor] = {}
        for descriptor in descriptors:
            if descriptor.key in providers:
                raise DuplicateProviderError(descriptor.key.value)
            providers[descriptor.key] = descriptor
        self._providers: Mapping[ProviderKey, ProviderDescriptor] = MappingProxyType(providers)

    def _lookup_key(self, key: ProviderKey | str) -> ProviderKey | None:
        if isinstance(key, ProviderKey):
            return key
        try:
            return ProviderKey(key)
        except ValueError:
            return None

    def get(self, key: ProviderKey | str) -> ProviderDescriptor:
        """Return the descriptor for `key`, raising `UnknownProviderError` when absent."""

        resolved = self._lookup_key(key)
        if resolved is None or resolved not in self._providers:
            raise UnknownProviderError(key if isinstance(key, str) else key.value)
        return self._providers[resolved]

    def find(self, key: ProviderKey | str) -> ProviderDescriptor | None:
        """Return the descriptor for `key`, or `None` when absent or malformed."""

        resolved = self._lookup_key(key)
        return None if resolved is None else self._providers.get(resolved)

    def by_identity_family(self, family: ProviderIdentityFamily) -> tuple[ProviderDescriptor, ...]:
        """Descriptors that authenticate through the given identity issuer."""

        return tuple(descriptor for descriptor in self._providers.values() if descriptor.identity_family is family)

    def __contains__(self, key: object) -> bool:
        return key in self._providers

    def __iter__(self) -> Iterator[ProviderDescriptor]:
        return iter(self._providers.values())

    def __len__(self) -> int:
        return len(self._providers)


def build_registry(descriptors: Sequence[ProviderDescriptor]) -> ProviderRegistry:
    """Build a closed registry; duplicate provider keys are a construction error."""

    return ProviderRegistry(descriptors)


DEFAULT_REGISTRY: Final[ProviderRegistry] = ProviderRegistry(DECLARED_PROVIDERS)
