## Purpose

Define immutable upstream account-provider descriptors and independent account lifecycle and activation state.

## Requirements

### Requirement: Upstream account providers are separately declared

The account-provider framework SHALL declare each upstream account family --
OpenAI Codex (ChatGPT), Gemini, Antigravity, Grok, Cursor, and GitHub Copilot
-- as its own provider descriptor with a unique provider key, a display name,
an identity family, a capability set, and a set of declared activation
programs. Descriptors SHALL be immutable code declarations, and no two
descriptors SHALL share a provider key.

#### Scenario: Roadmap providers are distinct descriptors

- **GIVEN** the default registry built from the declared descriptors
- **WHEN** its provider keys are listed
- **THEN** each of `openai_codex`, `gemini`, `antigravity`, `grok`, `cursor`,
  and `github_copilot` appears exactly once with its own descriptor

#### Scenario: Shared identity family does not merge providers

- **GIVEN** Gemini and Antigravity both declare the Google identity family
- **WHEN** the registry resolves descriptors by provider key
- **THEN** Gemini and Antigravity resolve to distinct descriptors with
  distinct provider keys, and the identity-family query returns exactly those
  two Google-family descriptors

### Requirement: Account state is scoped per provider and independent of identity family

Account lifecycle state SHALL be scoped to the pair of provider key and an
opaque provider-side account key. The identity family SHALL be descriptive
metadata only and SHALL NOT be used as an account state key. A lifecycle
change on one provider's account snapshot SHALL return a new snapshot and
SHALL NOT change any other provider's snapshot, including a snapshot of the
same underlying account on another provider.

#### Scenario: Antigravity ban leaves Gemini usable on the same Google account

- **GIVEN** a Gemini account snapshot and an Antigravity account snapshot that
  share one opaque Google account key, both active
- **WHEN** the Antigravity snapshot moves to `banned`
- **THEN** the Antigravity snapshot reports `banned` with an identity of
  (`antigravity`, account key)
- **AND** the Gemini snapshot still reports `active` with an identity of
  (`gemini`, account key)

#### Scenario: Transitions never mutate other snapshots

- **GIVEN** snapshots for two providers sharing an account key
- **WHEN** a lifecycle transition is applied to either snapshot
- **THEN** the starting snapshots keep their previous state and the result is
  a new snapshot for the same provider identity

### Requirement: Account lifecycle moves follow a declared graph

The account lifecycle SHALL support the states `active`, `paused`,
`reauth_required`, `banned`, and `retired`, moved only along a declared
transition graph in which `retired` is terminal. An undefined move SHALL raise
a state-transition error naming only the current and target state.

#### Scenario: Defined moves succeed and return new snapshots

- **GIVEN** an active account snapshot
- **WHEN** it is paused, resumed, marked reauth-required, recovered, banned,
  and retired in sequence
- **THEN** each step yields a snapshot in the requested state and the starting
  snapshot remains active

#### Scenario: Undefined moves are rejected safely

- **GIVEN** a banned account snapshot
- **WHEN** a caller attempts to move it directly to `active` or `paused`
- **THEN** the attempt raises a state-transition error carrying only the
  current and target state names

### Requirement: Activation programs are provider-scoped

A provider descriptor MAY declare activation programs, and only declared
programs SHALL be usable on that provider's accounts. Each declared program
SHALL carry its own activation state per account, moved only along a declared
transition graph over `not_activated`, `pending`, `activated`, `failed`, and
`revoked`. Using an undeclared program SHALL raise an error naming only the
provider key and program key.

#### Scenario: Antigravity promo never reaches Gemini

- **GIVEN** an Antigravity account and a Gemini account for the same Google
  account key; Antigravity declares `antigravity_promo`, Gemini declares no
  activation programs
- **WHEN** each account is asked for its `antigravity_promo` activation state
- **THEN** the Antigravity account answers, defaulting to `not_activated`
  before any activation record exists
- **AND** the Gemini account raises an unsupported-program error naming only
  `gemini` and `antigravity_promo`

#### Scenario: Activation moves follow their own graph

- **GIVEN** an Antigravity account with no promo record
- **WHEN** the promo moves through pending, activated, revoked, and back to
  pending
- **THEN** each step reports the requested activation state while undefined
  moves such as `not_activated` to `revoked` or `activated` to `pending` are
  rejected with the state-transition error

### Requirement: Activation state is independent of account lifecycle

Activation state SHALL be independent of account lifecycle state. Lifecycle
changes SHALL NOT read or write activation records, and activation changes
SHALL NOT change the lifecycle state. Revoking a program SHALL be an explicit
activation move.

#### Scenario: Promo activation survives lifecycle changes

- **GIVEN** an Antigravity account whose `antigravity_promo` is activated
- **WHEN** the account is paused and then banned
- **THEN** every resulting snapshot still reports `antigravity_promo` as
  `activated`, while the lifecycle states move to `paused` and then `banned`

#### Scenario: Activation changes leave lifecycle untouched

- **GIVEN** an active Antigravity account with no promo record
- **WHEN** the promo is moved to pending
- **THEN** the resulting snapshot reports the lifecycle state still `active`
  and the starting snapshot is unchanged
