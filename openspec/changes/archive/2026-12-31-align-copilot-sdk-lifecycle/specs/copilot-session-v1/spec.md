## ADDED Requirements

### Requirement: Owner operations start the authenticated SDK client before RPC

Each authorized model-list, create, turn or cancellation operation SHALL start its own client with automatic CLI login disabled before using RPC or session methods. Only catalog clients SHALL receive the owner's token at client scope. Sessions SHALL keep the existing token provider. Construction or startup failure SHALL return `copilot_runtime_unavailable` before session work, while a failed quota RPC SHALL retain `copilot_quota_unavailable`.

#### Scenario: An owner checks quota on a cold client

- **WHEN** a session is created or resumed for a turn
- **THEN** the connected client checks that owner's quota before any session work
- **AND** a failed connection sends no prompt and creates no durable session
- **AND** both create and resume explicitly allow only `custom:echo_marker` in the SDK tool filter

#### Scenario: An owner requests the catalog

- **WHEN** an authorized owner lists models
- **THEN** the default factory accepts that owner's credential, disables ambient login and returns only public model IDs
- **AND** a failed catalog call returns `copilot_catalog_unavailable` without SDK diagnostics

### Requirement: Copilot session grants require over an hour of remaining lifetime

A token with a known positive remaining lifetime of at most 3600 whole seconds SHALL cause session creation, turn and cancellation to return `409 copilot_access_renewal_required` before starting the SDK. The session callback SHALL enforce the same minimum without extending the grant. Expired grants SHALL retain the existing expiry error. Catalog and usage reads SHALL keep their existing authorization rules.

#### Scenario: An existing grant approaches expiry

- **WHEN** an owner's active grant reaches the session lifetime threshold
- **THEN** the next session operation requests renewal without quota or session work, the callback withholds the token and owner usage remains readable

### Requirement: SDK teardown preserves confirmed outcomes

The adapter SHALL attempt to stop every constructed client including after failed startup. If graceful shutdown fails, it SHALL attempt force-stop without exposing private exceptions, masking the original failure, discarding a confirmed result or replaying a prompt. An SDK cancellation failure SHALL return `copilot_cancel_unavailable` without claiming durable cancellation.

#### Scenario: A turn completes but shutdown fails

- **WHEN** the SDK returns an assistant response and then raises during shutdown
- **THEN** the adapter attempts force-stop, returns the answer and records the turn exactly once

#### Scenario: Cancellation fails before deletion

- **WHEN** cancellation cannot abort the SDK session
- **THEN** the operation returns a safe failure, preserves the existing session state and still attempts cleanup
