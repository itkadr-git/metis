## ADDED Requirements

### Requirement: Internal Metis ownership

Metis SHALL provide an internal autologin backend with the existing `/api/autologin` contract. Its registry, queue, browser profiles, and SMS state SHALL reside below the Metis data directory and SHALL be independent of the legacy pool. Passwords, TOTP secrets, phone numbers, SMS codes, and OAuth tokens SHALL be encrypted with the existing Metis encryption key or passed only as transient worker input; API responses and logs SHALL contain only non-secret state.

#### Scenario: Internal batch import

- **WHEN** an authorized operator imports a batch into the internal backend
- **THEN** Metis creates or updates its own isolated autologin records and durable queue
- **AND** no request is made to the legacy connector

#### Scenario: Stored sign-in credentials

- **WHEN** the internal backend persists email, password, and TOTP data
- **THEN** the credential payload is encrypted with the existing Metis key
- **AND** credential files are accessible only to the Metis runtime user

#### Scenario: Existing console uses the internal registry

- **WHEN** the server-only internal backend switch is enabled
- **THEN** list, import, and delete use the same dashboard API schemas without calling the legacy connector
- **AND** deleting a completed record removes its linked account through the existing Accounts service

#### Scenario: Browser worker is not available

- **WHEN** an internal account action requires a browser or SMS worker before that worker is available
- **THEN** the API returns an explicit conflict
- **AND** it does not report that a worker started or completed

### Requirement: Attempt-scoped device OAuth

Internal automatic sign-in SHALL use the lower-level device OAuth client without claiming the public OAuth singleton. Device auth IDs and tokens SHALL remain transient attempt data. Public device metadata SHALL be written only by the current attempt, and token output SHALL be rejected when that attempt has lost ownership. Successful output SHALL match the nested AuthFile contract consumed by Accounts import.

#### Scenario: Public OAuth flow is active

- **WHEN** an internal browser attempt starts device OAuth
- **THEN** it does not replace or cancel the public OAuth flow
- **AND** only the current attempt can publish its public device metadata

#### Scenario: Token arrives after cancellation

- **WHEN** device exchange returns tokens after the attempt has been cancelled or replaced
- **THEN** the token output is discarded
- **AND** no account import or success marker is created by the OAuth helper

### Requirement: Direct account onboarding

After automatic sign-in, the internal backend SHALL pass the resulting auth.json payload directly to the existing Accounts service. It SHALL preserve workspace identity, encrypted token storage, account status rules, and duplicate-slot behavior. Retrying onboarding for an existing identity SHALL update that identity without creating a duplicate account.

#### Scenario: Browser completion commits onboarding before success

- **WHEN** the browser driver reaches its completion screen
- **THEN** the attempt worker awaits the owned OAuth polling task and checks attempt ownership
- **AND** it marks the attempt done only after Accounts import succeeds
- **AND** cancellation or driver failure cancels and awaits the polling task

#### Scenario: OAuth identity differs from the imported record

- **WHEN** the OAuth result contains a different email from the autologin record
- **THEN** onboarding fails before Accounts import
- **AND** the failure marker contains no token or credential values

#### Scenario: OAuth result enters the current Metis database

- **WHEN** a browser worker obtains a completed auth.json payload
- **THEN** the internal backend imports it through the Accounts service in the current Metis database
- **AND** the resulting account ID is stored as a non-secret onboarding marker

#### Scenario: Onboarding failure remains retryable

- **WHEN** the Accounts service rejects or cannot persist an OAuth result
- **THEN** the autologin record retains a failed onboarding marker without token contents
- **AND** the legacy pool is not called or modified

### Requirement: Server-side connector authentication

The autologin dashboard API SHALL authenticate the existing admin dashboard session and require write access for every mutation. The connector bearer token SHALL be read from server-only configuration or a server-only token file and SHALL NOT be returned to the browser, written to logs, or included in upstream error messages. An unconfigured adapter SHALL return an explicit service-unavailable response without attempting a network request.

#### Scenario: Connector is not configured

- **WHEN** an operator opens the autologin page without connector configuration
- **THEN** the page reports that the connector is unavailable
- **AND** no credential or connector secret is exposed

#### Scenario: Unauthorized mutation

- **WHEN** a caller without dashboard write access submits import or an account action
- **THEN** the existing permission response is returned
- **AND** the connector is not called

### Requirement: Bounded batch import

`POST /api/autologin/import` SHALL accept at most 64 KiB of batch text and optional independent record, email/password, and password/TOTP separators. It SHALL forward those separators unchanged to the existing connector. An optional `keepProfiles` flag SHALL apply the connector's explicit persistent-profile marker before an account can enter the login queue; omitted flag SHALL retain the default temporary-profile behavior.

#### Scenario: Custom batch format

- **WHEN** an operator supplies a batch and explicit separators
- **THEN** each record is parsed with those separators
- **AND** parser errors are returned without passwords or TOTP secrets

### Requirement: Sign-in queue and browser controls

The dashboard SHALL expose account state and queue metadata from the connector. For an account with a live browser it SHALL expose the connector-provided screenshot and non-secret current-step metadata. Authorized operators SHALL be able to retry or cancel autologin, submit a phone number or replacement, submit an SMS code, reload or go back, and click the screenshot at scaled browser coordinates.

#### Scenario: Country follows the issued number

- **WHEN** a phone or replacement number is submitted
- **THEN** it is sent to the connector with its explicitly supplied country only when available
- **AND** the dashboard does not substitute Vietnam, the United States, or another default country

#### Scenario: Connector failure

- **WHEN** the connector rejects an action or is unreachable
- **THEN** the dashboard returns a bounded sanitized error
- **AND** it does not invent a successful account state

### Requirement: Atomic internal browser attempts

The internal backend SHALL assign a unique attempt ID under the shared state lock and SHALL allow only one active browser attempt across the local queue. Heartbeat, cancellation, and terminal state changes SHALL require the current attempt ID. A stale worker SHALL NOT alter a replacement attempt. Browser startup SHALL require email, password, and TOTP credentials.

#### Scenario: Stale worker finishes after a retry

- **WHEN** a worker finishes with an attempt ID that no longer owns the account
- **THEN** the completion is rejected
- **AND** the current attempt state and ownership remain unchanged

#### Scenario: Incomplete browser credentials

- **WHEN** an account lacks any required email, password, or TOTP field
- **THEN** browser claim fails with a credential-free validation error
- **AND** no attempt becomes active

#### Scenario: Controls use the current browser

- **WHEN** an internal attempt has a ready browser
- **THEN** screenshot, click, reload, and back operate on that attempt's browser handle
- **AND** coordinates outside the native 1280×800 viewport are rejected before dispatch

#### Scenario: Cancellation and shutdown release ownership

- **WHEN** an operator cancels or deletes an account, or the application shuts down
- **THEN** the supervisor cancels and awaits the owned worker and closes its browser before releasing attempt ownership
- **AND** a stale completion cannot overwrite the resulting state

### Requirement: Isolated direct codex-lb sign-in

Every batch submitted through the codex-lb autologin page SHALL use a separate account registry, credential store, login queue, browser namespace, and SMS state. The connector SHALL import OAuth data directly into codex-lb after automatic sign-in. It SHALL NOT create the account in the legacy account list, set legacy readiness, change legacy deployments, or detach the account from legacy routing.

#### Scenario: Automatic sign-in adds only a codex-lb account

- **WHEN** an account from the codex-lb queue finishes automatic sign-in
- **THEN** its OAuth data is imported directly into codex-lb without a manual export
- **AND** no account or deployment is created in the legacy pool

#### Scenario: Legacy and codex-lb queues operate independently

- **WHEN** the codex-lb autologin queue is started, stopped, or modified
- **THEN** the legacy account registry and its queue remain unchanged

#### Scenario: Direct import failure

- **WHEN** codex-lb rejects the imported OAuth data
- **THEN** the isolated account retains a non-secret failed onboarding marker for retry
- **AND** the legacy pool is not modified

#### Scenario: Operator deletes a direct sign-in account

- **WHEN** an authorized operator confirms deletion of the selected account
- **THEN** the dashboard deletes that account through the existing direct connector
- **AND** no other account or its sign-in process is changed

#### Scenario: Retry uses an existing codex-lb account

- **WHEN** a direct account already has an onboarding account ID
- **THEN** retry reactivates that account without importing a duplicate
- **AND** the legacy pool is not modified

#### Scenario: Repeated batch preserves completed onboarding

- **WHEN** a batch includes an account whose direct onboarding is already done
- **THEN** its marker remains done and no duplicate import is scheduled

### Requirement: SMS provider and operator controls

The autologin page SHALL expose manual, cdkfast, and onlinesim provider settings, an optional onlinesim API key and country code, cdkfast link counts, and a dedicated links field. The onlinesim key SHALL NOT be returned by any API response.

#### Scenario: Links are added without an account batch

- **WHEN** an operator supplies cdkfast links while the account batch is empty
- **THEN** the dedicated add-links action is enabled
- **AND** the dashboard forwards the links without calling account import or creating an account

#### Scenario: Provider settings preserve secrets

- **WHEN** an operator reads or updates provider settings
- **THEN** the response reports only whether the onlinesim key is configured
- **AND** the stored key is never returned

#### Scenario: Internal SMS state is durable and encrypted

- **WHEN** the internal backend stores provider settings or an SMS attempt containing a phone number
- **THEN** the settings and attempt are encrypted with the existing Metis key
- **AND** cdkfast links and operator commands survive a process restart below the Metis data directory

### Requirement: Automatic Cloudflare checkbox handling

When automatic sign-in shows Cloudflare human verification, the browser worker SHALL attempt up to three clicks inside the displayed checkbox before requesting operator help. It SHALL use the visible iframe position when available and the known checkbox position in the fixed browser viewport otherwise. An unresolved attempt SHALL retain the live browser window and expose the existing help state.

#### Scenario: Cloudflare checkbox resolves automatically

- **WHEN** the Cloudflare verification remains visible after the initial waiting interval
- **THEN** the worker clicks the displayed checkbox once
- **AND** the existing sign-in flow resumes when the challenge clears

#### Scenario: Cloudflare checkbox remains unresolved

- **WHEN** the iframe is unavailable or the challenge remains unresolved after the automatic click
- **THEN** the worker uses the fixed-viewport checkbox position when needed
- **AND** preserves the browser window before requesting operator help without restarting the sign-in

### Requirement: Durable SMS operator commands

The page SHALL provide durable commands to request a new number, advance to the next cdkfast link, and resume autopilot without killing its process. Number and link commands SHALL require a matching active SMS attempt.

#### Scenario: Operator replaces a WhatsApp-switched number

- **WHEN** OpenAI switches a number from SMS to WhatsApp
- **THEN** the operator can submit another international number and request replacement with SMS selected
- **AND** the connector selects the browser country from the issued number rather than a fixed default

#### Scenario: Operator clicks the live browser screenshot

- **WHEN** an authorized operator clicks a point on the screenshot
- **THEN** the dashboard scales the point to the browser viewport
- **AND** forwards one click to the existing connector input endpoint

#### Scenario: Rejected number moves immediately to another link

- **WHEN** an operator requests a new number after OpenAI rejected the current cdkfast number
- **THEN** the autopilot selects the next available link without waiting for the old lease to expire
- **AND** the sign-in process remains running

#### Scenario: Provider has no available numbers

- **WHEN** cdkfast rejects two number claims with HTTP 422
- **THEN** the autopilot rotates the carrier without releasing the account
- **AND** after a full carrier cycle it selects the next available link

#### Scenario: Provider rate limit

- **WHEN** cdkfast returns HTTP 429
- **THEN** the autopilot waits before retrying without consuming a claim attempt
- **AND** after two consecutive rate limits it selects the next available link

### Requirement: Existing-state migration

Metis SHALL provide an offline migration helper from the legacy chatgpt-pool layout into `LocalAutologinStore`. The helper SHALL require explicit legacy base and store root paths and SHALL NOT modify the legacy base. Reports and previews SHALL carry no credential values. Every legacy account number SHALL stay pinned to one store number.

#### Scenario: Secret-free preview

- **WHEN** the helper previews a legacy base
- **THEN** it reports per-record counts and markers only, such as field presence, state names, and queue membership
- **AND** no password, TOTP secret, refresh token, inbox value, or onlinesim key is included or written

#### Scenario: Numbers stay stable across reruns

- **WHEN** the migration is applied twice over the same legacy base
- **THEN** every legacy record keeps its pinned store number and no record, credential, queue entry, or marker is duplicated
- **AND** a migrated record deleted on the store side is skipped on rerun and its number is not reallocated

#### Scenario: Credentials are merged and encrypted

- **WHEN** the migration copies sign-in data into the store
- **THEN** values become readable only through the store decryptor as encrypted payloads
- **AND** an existing store credential value is never overwritten and only missing fields are filled

#### Scenario: Queue and onboarding markers migrate safely

- **WHEN** a legacy record was queued with complete sign-in data
- **THEN** the store queue keeps the legacy order and skips records with incomplete data
- **AND** complete records receive a non-secret pending onboarding marker without claiming a done import
- **AND** live legacy states become parked while legacy done states stay idle

#### Scenario: Existing records are linked

- **WHEN** the store already holds a record matching a legacy record by e-mail or label
- **THEN** the migration links that record and creates no duplicate

#### Scenario: Malformed legacy records

- **WHEN** a legacy file is unreadable or a value is rejected by the store
- **THEN** the run records a value-free error entry and continues with the remaining records

#### Scenario: Legacy base is never modified

- **WHEN** the helper previews or applies a migration
- **THEN** every file under the legacy base keeps its previous content
