## ADDED Requirements

### Requirement: Mixed model catalogs provide a consistent context budget

Every OpenAI-compatible model item in a list, Codex data alias or individual response SHALL include the same resolved budget in `limit.context` and `context_length`. Grok entries SHALL indicate the Responses protocol with `protocol: "response"` and `api_types: ["responses"]`.

#### Scenario: An assigned client reads a mixed list

- **WHEN** a key permits both Codex and Grok models
- **THEN** the client can parse the context budget of every model in `data` and select Responses for each Grok entry

## MODIFIED Requirements

### Requirement: Grok subscription source models stay out of the OpenAI-compatible catalog projection

A separate Grok projection SHALL list enabled streaming Responses models from the managed source only with current account support. The dashboard picker SHALL show them as `sourceOnly` even with an empty Codex registry. Client catalogs SHALL require explicit source assignment and exact model permission. An unavailable or forbidden model MUST be absent even from hidden metadata. Client payloads MUST exclude upstream mappings, source identifiers and private metadata.

#### Scenario: Dashboard and client have different visibility

- **GIVEN** a model supported by an active account with a current grant
- **WHEN** the picker requests `/api/models` and a permitted key requests `/v1/models`, `/v1/models/`, `/v1/models?client_version=1` and `/backend-api/codex/models`
- **THEN** the public `grok/<slug>` appears once in each applicable list and data alias, with Responses capability and the public context and output budgets
- **AND** `/v1/models/grok/<slug>` returns the same OpenAI-compatible item even with `client_version`

#### Scenario: An ineligible key or model is absent

- **WHEN** assignment is missing or revoked, exact or enforced model policy excludes the ID, a model or source is disabled, or the last eligible grant is lost
- **THEN** the next client list omits the model and its single-model lookup answers `404 model_not_found`
- **AND** an overlapping registry entry or another source cannot publish that ID

#### Scenario: Unconfirmed configuration and private metadata

- **WHEN** an operator has configured a manual source pending review or a managed model has private overrides and a different upstream name
- **THEN** unconfirmed configuration stays out of discovery and an eligible entry exposes only public model fields
