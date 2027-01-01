## ADDED Requirements

### Requirement: Auth Guardian renews expired managed Grok access

With Auth Guardian and leader election enabled, the leader SHALL periodically renew bounded batches of expired active Grok grants with a saved subject, renewal credential and matching confirmed inventory on an enabled managed pool. Renewal MUST NOT initiate interactive login, inference, account resumption or key assignment. Dashboard reads, preview and client requests MUST NOT trigger renewal.

#### Scenario: An operator controls automatic renewal on a narrow screen

- **WHEN** an operator views the Guardian setting at a viewport width of 320 pixels or more
- **THEN** the localized help, switch and inheritance controls fit inside the background job card with both inherited and saved values

#### Scenario: An expired grant returns to service

- **WHEN** xAI confirms a valid new access lifetime and the saved subject, and the new catalog confirms a previously mapped model
- **THEN** the same account, local reference and assigned client regain that model, preserving aliases, source configuration and key restrictions
- **AND** credentials rotate in encrypted storage, preserving the previous refresh token when omitted, before new model evidence becomes eligible

#### Scenario: Another owner or a lifecycle change intervenes

- **WHEN** workers overlap, or an account is paused, removed or replaced while the exchange is pending
- **THEN** at most one worker exchanges a claimed attempt and a stale success or rejection cannot change the newer account or publish inventory for it

#### Scenario: Renewal cannot establish fresh access

- **WHEN** xAI rejects the refresh grant with `invalid_grant`
- **THEN** only the unchanged active generation transitions to `reauth_required` and automatic exchange stops
- **AND** an unconfirmed subject, invalid lifetime, redirect or interrupted exchange MUST NOT replace credentials or cause automatic replay

#### Scenario: Egress or provider temporarily fails

- **WHEN** service route resolution fails or the refresh endpoint returns HTTP 429 or 5xx
- **THEN** the server never falls back from a configured route to direct egress and may make at most one delayed retry after an explicit temporary HTTP refusal
- **AND** the failed account does not prevent other accounts from being checked

#### Scenario: The catalog fails after renewal

- **WHEN** a renewed grant cannot confirm the catalog
- **THEN** it retains the new encrypted credentials, withholds old model evidence and allows a separate authorized synchronization without another exchange
