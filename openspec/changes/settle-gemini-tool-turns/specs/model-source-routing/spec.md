## ADDED Requirements

### Requirement: Internal Gemini project dispatch owns settlement and signed continuations

Internal Gemini dispatch SHALL claim capacity and enforce key limits before upstream I/O. It SHALL settle at most once. Signed calls require clean STOP, confirmed applicable settlement and renewed access on the original lease. Unconfirmed settlement, cancellation before publication, expired history or access loss MUST prevent success and tool issuance. All exits SHALL free capacity and attempt one log per admitted dispatch. Public Gemini routing MUST stay closed.

#### Scenario: Signed result continues in the same project

- **WHEN** a caller supplies a matching function result after a successful JSON or SSE project exchange
- **THEN** the next request replays the original signed call with the matching response without a manual history commit

#### Scenario: Finalization loses authority

- **WHEN** reservation settlement fails or the caller loses access while it is being settled
- **THEN** the rejected final batch yields a single failure and no replay evidence
- **AND** an already committed debit is neither repeated nor refunded

#### Scenario: Missing usage or interrupted dispatch

- **WHEN** a limited key receives no usage on an otherwise successful buffered response
- **THEN** the adapter fails with `usage_unavailable` and releases the reservation
- **AND** a limited stream follows the source estimate policy for missing usage or cancellation after delivered content, while a pre-content cancellation without usage releases the reservation

### Requirement: Gemini API usage is measured separately from subscriptions

Gemini project logs SHALL identify `gemini_api`, source, key and public model, distinguish provider, estimated and unavailable usage, and preserve measured cache counts including zero separately from missing counts. A missing complete catalog valuation SHALL remain null. An applicable monetary limit MUST NOT settle using an unknown price as zero.

#### Scenario: Usage differs in cache reporting

- **WHEN** the provider reports a positive count, explicit zero or no cache count
- **THEN** the log preserves the corresponding count and availability flag without inferring a measurement from estimates or missing tariffs
