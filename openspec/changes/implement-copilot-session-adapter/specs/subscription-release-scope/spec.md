# Spec Delta

## MODIFIED Requirements

### Requirement: The isolated build exposes only released subscription connectors

The build SHALL retain Codex transport, OpenAI-compatible sources, Grok subscription access and Cursor user-API-key onboarding. It MAY serve Cursor Agent v1 via `cursor_subscription`. It MAY expose user-bound GitHub Copilot device onboarding and owner-scoped SDK sessions, but MUST continue excluding dedicated Gemini and Antigravity onboarding, shared Copilot model pooling, bundled service tokens and ambient CLI tools. The dashboard SHALL offer only released connectors. Stored Antigravity activations MUST NOT authorize model access.

#### Scenario: An operator opens the account interface

- **WHEN** the installed build serves the dashboard and its API
- **THEN** Grok device authorization, Cursor account onboarding and user-bound Copilot onboarding and SDK sessions are available
- **AND** excluded provider-specific login, activation and shared model-pooling actions remain absent

#### Scenario: Copilot onboarding does not enable model serving

- **WHEN** an owner-bound Copilot account is stored
- **THEN** its credentials and organization do not register a model or permit shared pooling
- **AND** a separate SDK session decision is still required before execution

#### Scenario: An operator creates a model source

- **WHEN** an authorized operator selects a source kind
- **THEN** the compatible kind, Grok and completed Cursor Agent v1 serving remain available and an attempt to configure an excluded subscription kind is rejected
- **AND** the client catalog does not list models from an excluded subscription source

#### Scenario: A stored Antigravity identity matches another provider

- **WHEN** an active Antigravity record has both activations and an observed model under the same account key and project as a Gemini record without that model confirmation
- **THEN** the Gemini catalog omits the model and a Gemini request fails before account selection or upstream contact
- **AND** an independently authorized Gemini request can proceed after its own confirmation even if the Antigravity record is paused

#### Scenario: Account identifiers coincide across stored providers

- **WHEN** an authorized operator lists pre-existing records with the same account key, with or without a provider filter
- **THEN** the Cursor setup and attribution reference belong only to the matching Cursor row and no other provider inherits them
- **AND** the read preserves all underlying records
