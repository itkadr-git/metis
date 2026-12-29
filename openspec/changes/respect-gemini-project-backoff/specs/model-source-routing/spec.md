## ADDED Requirements

### Requirement: Gemini dispatch applies provider backoff after reservation release

Internal Gemini dispatch SHALL classify explicit rate, quota and server failures during model lookup or generation, including errors within HTTP 200. It MUST retain the claim through key release and apply the failure once only for a current grant after confirmed release or when no reservation applies. Cancellation before evidence, client limits and local errors MUST stay neutral. A paused route SHALL return a safe delay before generation without replay or owner substitution.

#### Scenario: Provider refusal and subsequent attempt

- **WHEN** the upstream responds with 429, structured quota exhaustion or 5xx, including a failure after STOP
- **THEN** the affected scope is paused after settlement and a new attempt during that pause receives a retry delay
- **AND** the error discloses no provider text, grant or project identity

#### Scenario: Stale or abandoned delivery

- **WHEN** a key release fails twice or the selected grant becomes stale during settlement
- **THEN** the account claim is released without applying a health change
- **AND** closing after the failure event preserves a previously classified refusal when release and grant checks succeed
