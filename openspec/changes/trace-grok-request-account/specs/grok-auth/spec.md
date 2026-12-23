## ADDED Requirements

### Requirement: Grok account references match request history

The Grok account list and the request log SHALL display the same local `providerAccountRef` for operators with conversation read and account write permissions. The reference MUST be independent of credentials and personal information. Reauthorization of the same stored row SHALL retain its reference. Deleting and recreating an account SHALL produce a different reference without rewriting historical requests.

#### Scenario: Identify a past attempt

- **WHEN** an operator searches the request log by the reference displayed on an account
- **THEN** the results identify attempts through that local record, including after a credential refresh
- **AND** a principal lacking either permission cannot identify the account from log fields or search totals
