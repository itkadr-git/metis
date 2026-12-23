## ADDED Requirements

### Requirement: Grok request log records the selected route

Native and v1 HTTP Responses SHALL record the validated Grok attempt's local `providerAccountRef` and `routeReason` for JSON and SSE. Only principals with both conversation read and account write permissions may view or search these fields. They MUST NOT contain account keys, credentials, request data or session keys, appear in model responses, replace a Codex account ID or be inferred for older history.

#### Scenario: Preference and owner

- **WHEN** selection uses fair rotation, an available preference, a busy or unavailable preference's alternative, or a required owner
- **THEN** the actual account is identified with `rotation`, `preferred`, `preferred_busy`, `preferred_unavailable` or `owner` respectively
- **AND** a concurrent temporary alternative does not overwrite another attempt's attribution

#### Scenario: Failure boundary

- **WHEN** egress or the final grant check fails before opening the relay
- **THEN** neither field is populated
- **AND** a provider rejection after a validated selection retains the attempted reference and reason

### Requirement: Grok usage origin is distinct from token counts

A Grok dispatch SHALL set `usageOrigin` to `provider` for observed usage, `estimated` for successfully settled estimates and `unavailable` otherwise. It SHALL preserve the existing settlement rules and MUST NOT write estimated counts as observed usage. The dashboard SHALL distinguish these origins in request details and accept absent fields.

#### Scenario: Missing usage on a limited key

- **WHEN** a stream finishes without provider usage and settlement uses a successful estimate
- **THEN** the log identifies the estimate and leaves measured counts null
- **AND** a released attempt without observed counters reports unavailable usage
