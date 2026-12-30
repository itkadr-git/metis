## Purpose

Define the operator, serving and upgrade boundaries of the Codex, Grok and Cursor build when existing data also includes other providers.

## Requirements

### Requirement: The isolated build exposes only released subscription connectors

The build SHALL retain Codex transport, OpenAI-compatible sources, Grok subscription access and Cursor user-API-key onboarding. It MAY serve Cursor Agent v1 via `cursor_subscription`. It MAY expose user-bound GitHub Copilot device onboarding and owner-scoped SDK sessions, but MUST continue excluding dedicated Gemini and Antigravity onboarding, shared Copilot model pooling, bundled service tokens and ambient CLI tools. The dashboard SHALL offer only released connectors. Stored Antigravity activations MUST NOT authorize model access.

#### Scenario: An operator creates a model source

- **WHEN** an authorized operator selects a source kind
- **THEN** the compatible kind, Grok and completed Cursor Agent v1 serving remain available and an attempt to configure an excluded subscription kind is rejected
- **AND** the client catalog does not list models from an excluded subscription source

#### Scenario: An operator opens the account interface

- **WHEN** the installed build serves the dashboard and its API
- **THEN** Grok device authorization, Cursor account onboarding and user-bound Copilot onboarding and SDK sessions are available
- **AND** excluded provider-specific login, activation and shared model-pooling actions remain absent

#### Scenario: Copilot onboarding does not enable model serving

- **WHEN** an owner-bound Copilot account is stored
- **THEN** its credentials and organization do not register a model or permit shared pooling
- **AND** a separate SDK session decision is still required before execution

#### Scenario: A stored Antigravity identity matches another provider

- **WHEN** an active Antigravity record has both activations and an observed model under the same account key and project as a Gemini record without that model confirmation
- **THEN** the Gemini catalog omits the model and a Gemini request fails before account selection or upstream contact
- **AND** an independently authorized Gemini request can proceed after its own confirmation even if the Antigravity record is paused

#### Scenario: Account identifiers coincide across stored providers

- **WHEN** an authorized operator lists pre-existing records with the same account key, with or without a provider filter
- **THEN** the Cursor setup and attribution reference belong only to the matching Cursor row and no other provider inherits them
- **AND** the read preserves all underlying records

### Requirement: Assembly preserves compatibility and version identity

The build SHALL preserve stored identities, encrypted data and unrelated client assignments across upgrade. Its server, frontend package and release metadata SHALL agree on the build version.

#### Scenario: Verify a candidate

- **WHEN** the gateway starts after the schema upgrade
- **THEN** its response version matches the packaged version and existing accounts keep their identity
- **AND** the operator can verify the older build against a restored pre-upgrade copy

### Requirement: Inactive local records remain isolated

The internal sign-in view and work queue SHALL project only supported records. An absent provider key SHALL retain legacy OpenAI behavior. Other unrecognized or invalid provider values MUST NOT grant access to a record, expose its state, dispatch work, or occupy visible queue positions. Existing records, their private files and deferred queue entries SHALL survive normal use of supported providers.

#### Scenario: An inactive entry is ahead of a supported one

- **WHEN** an operator lists the local records and the queue is drained
- **THEN** the supported record appears in the list and is considered within the normal bounded drain
- **AND** the inactive record is preserved on disk, including its original queue item
- **AND** direct operations against the inactive ID fail as unavailable before any action

#### Scenario: A Codex identity shares an email with another provider

- **WHEN** legacy migration or automatic Codex reauthentication matches by email, label, or recorded binding
- **THEN** only an OpenAI record is eligible and other providers' encrypted fields and markers remain untouched
- **AND** a conflicting pinned migration mapping is skipped explicitly
