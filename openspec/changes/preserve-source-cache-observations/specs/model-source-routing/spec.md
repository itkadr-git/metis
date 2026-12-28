# Spec Delta

## ADDED Requirements

### Requirement: Compatible source logs preserve cache observations

Compatible Chat Completions and native and v1 HTTP Responses SHALL log a provider-reported integer cached input from zero through the input count inclusive with `cacheReported=true` in JSON and SSE. Missing, malformed and out-of-range counts MUST yield `cachedInputTokens=null` and `cacheReported=false`. Logging SHALL keep the existing key settlement and response passthrough rules. Historical rows with a null flag SHALL retain their existing interpretation.

#### Scenario: Explicit endpoints survive aggregation

- **WHEN** a compatible source reports a miss, a full hit and an omission on three successful requests
- **THEN** the filtered report counts three eligible requests and includes only the first two in the measured sample before and after folding

#### Scenario: A capped count is not evidence

- **WHEN** a source reports more cached tokens than input tokens
- **THEN** the normalized settlement count stays capped but the log and report treat the cache observation as unknown

### Requirement: Gemini usage translation preserves optional cache counts

Gemini usage translation SHALL project a complete `usageMetadata` snapshot to Responses usage without adding cumulative events. It SHALL preserve an explicit in-range `cachedContentTokenCount` including zero and omit a missing or invalid one. Invalid required counts MUST NOT manufacture usable input or output. This translation MUST NOT activate a connector or infer a provider from a compatible model name.

#### Scenario: A later snapshot omits the counter

- **WHEN** a later complete Gemini usage snapshot omits the cache counter supplied earlier
- **THEN** the resulting Responses usage reports the later token totals with unknown cache usage
