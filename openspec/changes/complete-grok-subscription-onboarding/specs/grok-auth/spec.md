## RENAMED Requirements

- FROM: `### Requirement: Success persists tokens once and answers identity only`
- TO: `### Requirement: Success persists tokens once and reports account and setup separately`

## MODIFIED Requirements

### Requirement: Success persists tokens once and reports account and setup separately

On a token response carrying a provider subject and a refresh token, the
service SHALL derive the account key from the stable provider subject,
persist the access, refresh, and id tokens through the existing encrypted
onboarding path, and return the stored account's identity and lifecycle
view with `created`, previous state and a separate `sourceSetup` summary.
A response without a usable subject or without a refresh token SHALL fail
the flow safely with a fixed message and write nothing.

#### Scenario: First success lands one encrypted active record

- **GIVEN** a pending flow whose provider poll returns access, refresh, and
  id tokens for a subject
- **WHEN** the poll succeeds
- **THEN** the store holds exactly one `grok` record keyed by the subject
  carrying ciphertext that decrypts to the three token values, and the
  answer reports the account view, `created`, and no previous state

#### Scenario: Shape failures after success write nothing

- **GIVEN** token responses without a subject or without a refresh token
- **WHEN** each poll completes
- **THEN** each flow turns terminal `error` with its fixed safe message and
  no store row is written

## ADDED Requirements

### Requirement: Grok authorization and catalog setup have independent outcomes

Dashboard and worker flows SHALL save the subject once, prefer ID-token claims with access-token fallback, retain access expiry and respect pauses. Polls SHALL expose `sourceSetup` separately and MUST NOT repeat grant exchange or discovery. A write-enabled admin SHALL be able to retry discovery alone with `POST /api/provider-accounts/grok/auth/sync` and the saved `accountKey`. Responses MUST NOT contain credentials or raw provider errors.

#### Scenario: Successful authorization discovers the account models

- **WHEN** a new active account authorizes in the dashboard or worker
- **THEN** its encrypted account is saved and its eligible catalog determines the model mappings, with no automatic client key assignments

#### Scenario: Catalog temporarily unavailable

- **WHEN** authorization succeeds but catalog discovery fails
- **THEN** login stays successful, setup reports `catalog_unavailable`, and a separate authorized sync can recover without another login

#### Scenario: Reauthorization while paused

- **WHEN** a paused account is reauthorized
- **THEN** the account stays paused and setup reports `account_inactive` without fetching or enabling a route

#### Scenario: Setup retry requires admin write access

- **WHEN** a read-only or non-admin operator requests synchronization
- **THEN** the request fails before account lookup or upstream work

### Requirement: Operators can complete setup after sign-in

The provider account list SHALL distinguish Grok authorization and source setup, using a safe `sourceSetup` summary. The existing Grok account row SHALL offer a separate catalog refresh action to permitted operators. The dashboard SHALL refresh provider accounts and sources after sync, indicate disabled, conflicting or unavailable configuration, and never retry OAuth or grant a client key automatically.

#### Scenario: An existing account has no catalog

- **WHEN** an administrator refreshes the account inventory from its row
- **THEN** the row reflects the new setup result and the operator can proceed to explicit key assignment

#### Scenario: A stale or missing inventory

- **WHEN** the server has no current observation for an account
- **THEN** the UI distinguishes an unconfirmed catalog from a failed login and offers no mutation to a read-only viewer
