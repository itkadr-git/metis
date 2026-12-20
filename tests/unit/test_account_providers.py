"""Unit coverage for the account-provider framework.

Focus: providers stay isolated from each other, the Google split keeps Gemini
usable when Antigravity on the same Google account is banned, activation
programs (Antigravity promo) are a separate axis from account lifecycle, the
registry is immutable with safe lookup errors, and no model carries secrets.
"""

from __future__ import annotations

import dataclasses
from types import MappingProxyType
from typing import Any, cast

import pytest

from app.modules.account_providers import (
    DECLARED_PROVIDERS,
    DEFAULT_REGISTRY,
    ActivationProgram,
    DuplicateProviderError,
    InvalidAccountIdentityError,
    ProviderAccountSnapshot,
    ProviderAccountState,
    ProviderActivationState,
    ProviderCapability,
    ProviderDescriptor,
    ProviderIdentityFamily,
    ProviderKey,
    ProviderRegistry,
    ProviderStateTransitionError,
    UnknownProviderError,
    UnsupportedActivationProgramError,
    build_registry,
    transition_account_state,
    transition_activation_state,
)

SECRET_FIELD_MARKERS = ("token", "secret", "password", "credential", "api_key")

GOOGLE_ACCOUNT_KEY = "google-account-123"


def snapshot(
    provider_key: ProviderKey,
    account_key: str = GOOGLE_ACCOUNT_KEY,
    state: ProviderAccountState = ProviderAccountState.ACTIVE,
) -> ProviderAccountSnapshot:
    return ProviderAccountSnapshot(
        provider=DEFAULT_REGISTRY.get(provider_key),
        account_key=account_key,
        state=state,
    )


# --- Registry: declared providers, lookup, immutability -----------------------


def test_default_registry_declares_codex_and_roadmap_providers_separately() -> None:
    keys = {descriptor.key for descriptor in DEFAULT_REGISTRY}

    assert keys == set(ProviderKey)
    assert len(DECLARED_PROVIDERS) == len(set(DECLARED_PROVIDERS))
    for provider_key in ProviderKey:
        assert DEFAULT_REGISTRY.get(provider_key).key is provider_key


def test_gemini_and_antigravity_share_google_family_but_are_distinct_providers() -> None:
    gemini = DEFAULT_REGISTRY.get(ProviderKey.GEMINI)
    antigravity = DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY)

    assert gemini is not antigravity
    assert gemini.identity_family is ProviderIdentityFamily.GOOGLE
    assert antigravity.identity_family is ProviderIdentityFamily.GOOGLE
    assert {descriptor.key for descriptor in DEFAULT_REGISTRY.by_identity_family(ProviderIdentityFamily.GOOGLE)} == {
        ProviderKey.GEMINI,
        ProviderKey.ANTIGRAVITY,
    }


def test_every_declared_provider_serves_requests() -> None:
    for descriptor in DECLARED_PROVIDERS:
        assert ProviderCapability.REQUEST_SERVING in descriptor.capabilities


def test_descriptors_declare_the_refresh_credential_profile() -> None:
    optional = {descriptor.key for descriptor in DECLARED_PROVIDERS if not descriptor.refresh_required}
    required = {descriptor.key for descriptor in DECLARED_PROVIDERS if descriptor.refresh_required}

    assert optional == {ProviderKey.CURSOR, ProviderKey.GITHUB_COPILOT}
    assert required == {
        ProviderKey.OPENAI_CODEX,
        ProviderKey.GEMINI,
        ProviderKey.ANTIGRAVITY,
        ProviderKey.GROK,
    }


def test_refresh_profile_defaults_to_required_and_is_immutable() -> None:
    fields = {field.name: field for field in dataclasses.fields(ProviderDescriptor)}

    assert fields["refresh_required"].default is True
    assert ProviderDescriptor.__dataclass_params__.frozen is True
    cursor = cast("Any", DEFAULT_REGISTRY.get(ProviderKey.CURSOR))
    with pytest.raises(dataclasses.FrozenInstanceError):
        cursor.refresh_required = True


def test_registry_lookup_accepts_string_keys() -> None:
    assert DEFAULT_REGISTRY.get("gemini").key is ProviderKey.GEMINI
    assert DEFAULT_REGISTRY.find("no-such-provider") is None
    assert DEFAULT_REGISTRY.find(ProviderKey.GROK) is DEFAULT_REGISTRY.get(ProviderKey.GROK)


def test_unknown_provider_lookup_raises_safe_error() -> None:
    with pytest.raises(UnknownProviderError) as raised:
        DEFAULT_REGISTRY.get("no-such-provider")

    assert raised.value.provider_key == "no-such-provider"
    assert str(raised.value) == "unknown account provider: 'no-such-provider'"


def test_registry_exposes_lookups_only() -> None:
    public_api = {name for name in dir(ProviderRegistry) if not name.startswith("_")}

    assert public_api == {"by_identity_family", "find", "get"}


def test_registry_storage_is_frozen() -> None:
    providers = cast("Any", DEFAULT_REGISTRY._providers)  # noqa: SLF001

    assert isinstance(DEFAULT_REGISTRY._providers, MappingProxyType)  # noqa: SLF001
    with pytest.raises(TypeError):
        providers[ProviderKey.CURSOR] = DEFAULT_REGISTRY.get(ProviderKey.CURSOR)


def test_build_registry_rejects_duplicate_keys() -> None:
    codex = DEFAULT_REGISTRY.get(ProviderKey.OPENAI_CODEX)

    with pytest.raises(DuplicateProviderError) as raised:
        build_registry([codex, codex])

    assert raised.value.provider_key == ProviderKey.OPENAI_CODEX.value


# --- Provider models carry no secrets -----------------------------------------


def test_provider_models_carry_no_secret_fields() -> None:
    for model in (ProviderDescriptor, ProviderAccountSnapshot):
        for field in dataclasses.fields(model):
            assert not any(marker in field.name.lower() for marker in SECRET_FIELD_MARKERS), (
                model.__name__,
                field.name,
            )


def test_account_snapshot_requires_an_opaque_account_key() -> None:
    with pytest.raises(InvalidAccountIdentityError) as raised:
        snapshot(ProviderKey.GEMINI, account_key="")

    assert raised.value.provider_key == ProviderKey.GEMINI.value


# --- Account lifecycle ---------------------------------------------------------


def test_account_lifecycle_follows_the_declared_graph() -> None:
    account = snapshot(ProviderKey.OPENAI_CODEX)

    paused = account.with_state(ProviderAccountState.PAUSED)
    resumed = paused.with_state(ProviderAccountState.ACTIVE)
    reauth = resumed.with_state(ProviderAccountState.REAUTH_REQUIRED)
    recovered = reauth.with_state(ProviderAccountState.ACTIVE)
    banned = recovered.with_state(ProviderAccountState.BANNED)
    retired = banned.with_state(ProviderAccountState.RETIRED)

    assert [step.state for step in (paused, resumed, reauth, recovered, banned, retired)] == [
        ProviderAccountState.PAUSED,
        ProviderAccountState.ACTIVE,
        ProviderAccountState.REAUTH_REQUIRED,
        ProviderAccountState.ACTIVE,
        ProviderAccountState.BANNED,
        ProviderAccountState.RETIRED,
    ]
    assert account.state is ProviderAccountState.ACTIVE


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (ProviderAccountState.RETIRED, ProviderAccountState.ACTIVE),
        (ProviderAccountState.BANNED, ProviderAccountState.ACTIVE),
        (ProviderAccountState.BANNED, ProviderAccountState.PAUSED),
        (ProviderAccountState.PAUSED, ProviderAccountState.REAUTH_REQUIRED),
        (ProviderAccountState.ACTIVE, ProviderAccountState.ACTIVE),
    ],
)
def test_undefined_account_lifecycle_moves_are_rejected(
    current: ProviderAccountState, target: ProviderAccountState
) -> None:
    with pytest.raises(ProviderStateTransitionError) as raised:
        transition_account_state(current, target)

    assert (raised.value.current, raised.value.target) == (current.value, target.value)


# --- Provider isolation and the Google split -----------------------------------


def test_antigravity_ban_leaves_gemini_usable_for_the_same_google_account() -> None:
    gemini = snapshot(ProviderKey.GEMINI)
    antigravity = snapshot(ProviderKey.ANTIGRAVITY)
    assert gemini.identity[1] == antigravity.identity[1]

    banned = antigravity.with_state(ProviderAccountState.BANNED)

    assert banned.state is ProviderAccountState.BANNED
    assert gemini.state is ProviderAccountState.ACTIVE
    assert gemini.identity != banned.identity


def test_transitions_never_mutate_the_snapshot_they_start_from() -> None:
    gemini = snapshot(ProviderKey.GEMINI)
    antigravity = snapshot(ProviderKey.ANTIGRAVITY)

    antigravity.with_state(ProviderAccountState.PAUSED)

    assert gemini.state is ProviderAccountState.ACTIVE
    assert antigravity.state is ProviderAccountState.ACTIVE


def test_same_account_key_on_different_providers_is_two_isolated_states() -> None:
    gemini = snapshot(ProviderKey.GEMINI, account_key="account-42")
    grok = snapshot(ProviderKey.GROK, account_key="account-42")

    assert gemini.identity != grok.identity

    grok_banned = grok.with_state(ProviderAccountState.BANNED)
    assert gemini.state is ProviderAccountState.ACTIVE
    assert grok_banned.state is ProviderAccountState.BANNED


# --- Activation programs: separate axis, provider-scoped -----------------------


def test_antigravity_declares_its_programs_and_gemini_declares_none() -> None:
    antigravity = DEFAULT_REGISTRY.get(ProviderKey.ANTIGRAVITY)
    gemini = DEFAULT_REGISTRY.get(ProviderKey.GEMINI)

    assert antigravity.activation_programs == frozenset(
        {ActivationProgram.ANTIGRAVITY_PROMO, ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION}
    )
    assert ActivationProgram.ANTIGRAVITY_PROMO.value == "antigravity_promo"
    assert ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION.value == "antigravity_account_activation"
    assert gemini.activation_programs == frozenset()
    assert snapshot(ProviderKey.ANTIGRAVITY).activation(ActivationProgram.ANTIGRAVITY_PROMO) is (
        ProviderActivationState.NOT_ACTIVATED
    )
    assert snapshot(ProviderKey.ANTIGRAVITY).activation(ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION) is (
        ProviderActivationState.NOT_ACTIVATED
    )


def test_gemini_rejects_the_antigravity_promo_program() -> None:
    gemini = snapshot(ProviderKey.GEMINI)

    with pytest.raises(UnsupportedActivationProgramError) as raised:
        gemini.activation(ActivationProgram.ANTIGRAVITY_PROMO)

    assert (raised.value.provider_key, raised.value.program) == ("gemini", "antigravity_promo")


def test_antigravity_promo_walks_its_own_activation_graph() -> None:
    account = snapshot(ProviderKey.ANTIGRAVITY)

    pending = account.with_activation(ActivationProgram.ANTIGRAVITY_PROMO, ProviderActivationState.PENDING)
    activated = pending.with_activation(ActivationProgram.ANTIGRAVITY_PROMO, ProviderActivationState.ACTIVATED)
    revoked = activated.with_activation(ActivationProgram.ANTIGRAVITY_PROMO, ProviderActivationState.REVOKED)
    re_enrolled = revoked.with_activation(ActivationProgram.ANTIGRAVITY_PROMO, ProviderActivationState.PENDING)

    assert [
        step.activation(ActivationProgram.ANTIGRAVITY_PROMO) for step in (pending, activated, revoked, re_enrolled)
    ] == [
        ProviderActivationState.PENDING,
        ProviderActivationState.ACTIVATED,
        ProviderActivationState.REVOKED,
        ProviderActivationState.PENDING,
    ]
    assert account.activation(ActivationProgram.ANTIGRAVITY_PROMO) is ProviderActivationState.NOT_ACTIVATED


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (ProviderActivationState.NOT_ACTIVATED, ProviderActivationState.REVOKED),
        (ProviderActivationState.ACTIVATED, ProviderActivationState.PENDING),
        (ProviderActivationState.ACTIVATED, ProviderActivationState.FAILED),
        (ProviderActivationState.REVOKED, ProviderActivationState.ACTIVATED),
    ],
)
def test_undefined_activation_moves_are_rejected(
    current: ProviderActivationState, target: ProviderActivationState
) -> None:
    with pytest.raises(ProviderStateTransitionError):
        transition_activation_state(current, target)


def test_promo_activation_survives_account_lifecycle_changes_on_the_same_account() -> None:
    antigravity = snapshot(ProviderKey.ANTIGRAVITY).with_activation(
        ActivationProgram.ANTIGRAVITY_PROMO, ProviderActivationState.ACTIVATED
    )

    paused = antigravity.with_state(ProviderAccountState.PAUSED)
    banned = paused.with_state(ProviderAccountState.BANNED)

    for step in (paused, banned):
        assert step.activation(ActivationProgram.ANTIGRAVITY_PROMO) is ProviderActivationState.ACTIVATED
    assert banned.state is ProviderAccountState.BANNED
    assert antigravity.state is ProviderAccountState.ACTIVE


def test_activation_change_leaves_lifecycle_state_untouched() -> None:
    account = snapshot(ProviderKey.ANTIGRAVITY)
    assert account.state is ProviderAccountState.ACTIVE

    pending = account.with_activation(ActivationProgram.ANTIGRAVITY_PROMO, ProviderActivationState.PENDING)

    assert pending.state is ProviderAccountState.ACTIVE
    assert pending.activation(ActivationProgram.ANTIGRAVITY_PROMO) is ProviderActivationState.PENDING
    assert account.state is ProviderAccountState.ACTIVE
    assert account.activation(ActivationProgram.ANTIGRAVITY_PROMO) is ProviderActivationState.NOT_ACTIVATED


def test_promo_activation_is_never_shared_across_providers() -> None:
    gemini = snapshot(ProviderKey.GEMINI)
    antigravity = snapshot(ProviderKey.ANTIGRAVITY).with_activation(
        ActivationProgram.ANTIGRAVITY_PROMO, ProviderActivationState.ACTIVATED
    )

    with pytest.raises(UnsupportedActivationProgramError):
        gemini.activation(ActivationProgram.ANTIGRAVITY_PROMO)
    assert antigravity.activation(ActivationProgram.ANTIGRAVITY_PROMO) is ProviderActivationState.ACTIVATED
