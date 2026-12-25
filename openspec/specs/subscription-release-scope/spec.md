## Purpose

Define the operator, serving and upgrade boundaries of the Codex, Grok and Cursor build when existing data also includes other providers.

## Requirements

### Requirement: The isolated build exposes only released subscription connectors

The build SHALL retain the existing Codex transport, general OpenAI-compatible sources, the Grok subscription journey and Cursor user-API-key account onboarding. It MAY expose the completed Cursor Agent v1 serving path through `cursor_subscription` model sources. It MUST NOT expose dedicated Gemini, Antigravity or GitHub Copilot onboarding, activation, autologin workers or subscription serving. The dashboard SHALL offer only released connectors. The build MUST NOT include credentials for excluded provider integrations.

#### Scenario: An operator creates a model source

- **WHEN** an authorized operator selects a source kind
- **THEN** the compatible kind, Grok and completed Cursor Agent v1 serving remain available and an attempt to configure an excluded subscription kind is rejected
- **AND** the client catalog does not list models from an excluded subscription source

#### Scenario: An operator opens the account interface

- **WHEN** the installed build serves the dashboard and its API
- **THEN** Grok device authorization and Cursor account onboarding are available and excluded provider-specific login and activation actions are absent
- **AND** provider descriptors remain available for storage compatibility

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
