## ADDED Requirements

### Requirement: Operators review Grok catalog changes in the dashboard

Both the saved account row and post-login recovery SHALL preview Grok synchronization before an operator confirms it. The panel SHALL show source choice, pool-wide scope and public mapping differences, preserve client key assignments, and allow writes only for an active account with write access and a valid ready plan. Cancellation and source selection MUST NOT publish a plan.

#### Scenario: Explicit source choice

- **WHEN** more than one candidate requires review
- **THEN** the panel offers the eligible sources, identifies the current and proposed owner, and shows additions, retained aliases, disabled and unconfirmed models and naming conflicts as applicable
- **AND** a blocked, conflicting or incomplete preview cannot be applied

#### Scenario: Confirm or cancel

- **WHEN** the operator confirms a ready preview
- **THEN** the panel submits only its account key, reviewed source ID and revision once and refreshes the account and dependent catalogs
- **AND** cancelling before confirmation leaves source and client key state untouched

#### Scenario: A stale or unsuccessful confirmation

- **WHEN** the server rejects an outdated plan or the write result cannot be verified
- **THEN** the panel discards the proposal and offers a fresh review without resubmitting it or showing private errors
