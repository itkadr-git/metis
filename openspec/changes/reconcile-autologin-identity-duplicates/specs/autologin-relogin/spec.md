## MODIFIED Requirements

### Requirement: Identity-to-record mapping

The scheduler SHALL map each `reauth_required` account to at most one record, preferring the marker account ID and then a unique case-insensitive email match among unowned records. Non-reauth, unmatched, and ambiguous accounts SHALL be skipped with counted reasons. An owned record MAY map to a duplicate only when owner and duplicate share non-empty ChatGPT account ID, normalized email, and workspace ID; all other ownership bypasses SHALL be rejected.

#### Scenario: Onboarding marker binds the record

- **WHEN** a reauth-required account's ID equals an autologin record's onboarding marker account ID
- **THEN** that record is the only mapping candidate for the account

#### Scenario: Email fallback for unowned records

- **WHEN** no record carries a marker for the account and exactly one unowned record holds the same email case-insensitively
- **THEN** that record is mapped

#### Scenario: Exact upstream identity duplicate uses the owned record

- **GIVEN** an autologin record is bound to an active account
- **AND** a reauth-required row has the same non-empty ChatGPT account ID, email, and workspace ID
- **WHEN** the scheduler plans automatic reauthentication
- **THEN** it maps the owned record to the duplicate for identity-aware reconciliation

#### Scenario: Similar email does not bypass ownership

- **WHEN** an owned record and a reauth-required row share only an email, lack a non-empty shared ChatGPT account ID, have different workspaces, or produce multiple candidates
- **THEN** the tick enqueues nothing for that row and counts it as unmapped or ambiguous

#### Scenario: Missing identity

- **WHEN** a reauth-required account has no matching autologin record
- **THEN** the tick enqueues nothing for it and counts it as unmapped

#### Scenario: Ambiguous identity

- **WHEN** several records carry the same marker account ID or several eligible records match the same identity
- **THEN** the tick enqueues nothing for the account and counts the match as ambiguous

#### Scenario: Non-reauth accounts are ignored

- **WHEN** a listed account is active, rate limited, quota exceeded, paused, or deactivated
- **THEN** the tick does not enqueue any record for it

## ADDED Requirements

### Requirement: Browser onboarding reconciles upstream identity duplicates

Successful internal browser onboarding SHALL persist credentials through the existing identity-aware account upsert. The upsert SHALL replace the canonical row for the upstream ChatGPT identity and consolidate exact duplicates with their existing usage attribution. Ordinary dashboard imports SHALL retain their configured email-overwrite behavior.

#### Scenario: Successful sign-in removes an exact duplicate

- **GIVEN** an active canonical row and a `reauth_required` row share the same upstream ChatGPT account ID, email, and workspace ID
- **WHEN** internal browser onboarding receives valid fresh OAuth credentials for that identity
- **THEN** it refreshes the canonical row to active and consolidates the duplicate through the identity-aware repository path
- **AND** the onboarding marker points to the surviving canonical account ID

#### Scenario: Ordinary import remains unchanged

- **WHEN** the dashboard imports credentials without browser reauthentication
- **THEN** the account service uses the ordinary configured slot upsert and does not enable identity reconciliation implicitly
