## MODIFIED Requirements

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
