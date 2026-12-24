## ADDED Requirements

### Requirement: Grok billing observations are bounded and scoped to the authorized account

During successful catalog synchronization, the gateway SHALL read weekly `GET /v1/billing?format=credits` and monthly `GET /v1/billing` through the same resolved service route or explicitly allowed direct egress as model discovery. Billing discovery SHALL use bounded time and response size, reject redirects and invalid payloads, and MUST NOT perform inference or consume model quota. The gateway SHALL normalize only declared plan, usage, period and balance fields and MUST NOT persist or expose credentials, raw response bodies, request headers or provider error prose.

#### Scenario: Tariff changes are visible after synchronization

- **WHEN** an account's monthly billing response changes from a SuperGrok limit to a SuperGrok Heavy limit
- **THEN** the next successful synchronization stores and exposes the new plan and normalized monthly values for that account
- **AND** another account's plan and usage remain unchanged

#### Scenario: Billing fails after model discovery succeeds

- **WHEN** the model catalog succeeds but both billing windows fail
- **THEN** the catalog refresh and its models remain configured
- **AND** the previous billing snapshot remains available without another OAuth exchange

### Requirement: Billing snapshots preserve successful domains and current ownership

The gateway SHALL store at most one normalized billing snapshot per provider account and SHALL merge newly successful weekly or monthly domains with the corresponding previous domains. A failed or invalid window MUST NOT erase that window's last successful values. A result from a superseded synchronization attempt or credential generation MUST NOT replace current billing state. Billing preview SHALL remain read-only. The provider-account setup control SHALL display the stored plan, available weekly and monthly usage percentages, and partial-window status when those values are present.

#### Scenario: One billing window fails

- **WHEN** a previous snapshot contains weekly and monthly observations and a refresh updates only the weekly window
- **THEN** the new weekly values and previous monthly values are exposed together with an explicit partial-window indication

#### Scenario: A late billing result loses

- **WHEN** an earlier billing refresh finishes after a newer attempt or credential replacement
- **THEN** the stale result cannot change the stored billing snapshot

#### Scenario: Stored observations are exposed safely

- **WHEN** an operator reads provider accounts after synchronization
- **THEN** each Grok `sourceSetup` contains only that account's normalized billing snapshot and observation time
- **AND** a catalog preview does not trigger billing discovery or modify the stored billing snapshot

#### Scenario: The operator sees the synchronized tariff and quota state

- **WHEN** a provider account has a stored plan, weekly and monthly percentages, and a partial-window indication
- **THEN** the setup control shows those values in the operator's selected language without exposing raw billing data
