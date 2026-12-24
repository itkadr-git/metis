## ADDED Requirements

### Requirement: Operators can probe one explicitly selected Grok account

`POST /api/provider-accounts/grok/probe` SHALL require a dashboard session, admin and write access, and a body containing `accountKey`, `apiKeyId`, `model` (the exact public model) and JSON boolean `confirmed: true`. Before contacting the provider it SHALL verify that the Grok account is active, its source setup is configured for the model, and the active, unexpired key can use exactly that source and model under the existing assignment and model policies.

The probe SHALL request a short reply using one existing Grok serving stream with `stream: true` and `store: false`, pinned to the account and its current credential generation. A missing, changed or unavailable grant MUST NOT fall back to another account, source or Codex. The probe SHALL use the normal serving health settlement and MUST NOT edit client key policy or reserve client usage.

For an accepted probe the API SHALL report `outcome`, `probeId`, `startedAt`, `completedAt`, `publicModel`, `actualModel` (the configured upstream mapping), the stored account `billing` observation if present, and `upstreamResponseId` if available in a safe identifier format. An attempt that fails SHALL report an existing safe `errorCode`. Refused preconditions SHALL use the dashboard error envelope. Neither response SHALL include generated content, request input, tokens, key material, upstream error text, URLs or stack details.

#### Scenario: Explicitly confirmed probe of an eligible account

- **WHEN** a write-enabled dashboard administrator confirms a probe for a configured model and an eligible key
- **THEN** exactly one Grok stream runs for the named credential generation
- **AND** the response reports the outcome and safe metadata only

#### Scenario: Ineligible probe is refused before dispatch

- **WHEN** confirmation is missing or not the boolean `true`, the account is inactive, or the key or model is ineligible
- **THEN** the gateway rejects the request without contacting a provider

#### Scenario: Chosen owner is unavailable or the stream fails

- **WHEN** the chosen grant is unavailable at dispatch or the stream fails
- **THEN** the probe reports an existing safe code without retrying, using another Grok account or calling Codex
