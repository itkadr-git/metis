## ADDED Requirements

### Requirement: Grok log preserves measured cache usage

For native and v1 HTTP Responses, JSON and SSE, Grok logging SHALL store a valid explicit cached input count including zero with `cacheReported=true`. It SHALL store null cached input with `cacheReported=false` for absent or invalid counts, including counts exceeding input. Historical rows without provenance SHALL retain a null flag. Logging MUST NOT change settlement or substitute an estimate for a measurement.

#### Scenario: Explicit zero and omission

- **WHEN** a Grok completion reports zero cached tokens and another omits the counter
- **THEN** the request log exposes `cachedInputTokens` as zero and null respectively, with distinct presence flags
