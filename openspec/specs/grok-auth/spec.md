## Purpose

Define the xAI (Grok) device-flow OAuth surface: the RFC 8628 client
contracts against `auth.x.ai` (device authorization, token polling, refresh,
claims extraction), the dashboard device-onboarding increment that turns a
completed device authorization into one encrypted provider-account record,
the independently retryable handoff to [Grok model discovery](../grok-model-source/spec.md),
and the credential-safety guarantees that hold across all of it.

## Requirements

### Requirement: Device authorization uses the public xAI endpoints and Grok CLI identity

The Grok device flow SHALL start at xAI's device authorization endpoint
(`https://auth.x.ai/oauth2/device/code`) as a form-encoded POST carrying the
public Grok CLI client id and the Grok CLI scope set (`openid profile email
offline_access grok-cli:access api:access`), and SHALL return the device
code, user code, verification URL, poll interval and expiry from the
response.

#### Scenario: Device authorization offer is parsed

- **GIVEN** the xAI device endpoint returns the full device authorization
  payload
- **WHEN** the device authorization is requested
- **THEN** the returned offer carries the device code, the user code, the
  verification URL, the interval and the expiry from the response

#### Scenario: Server error descriptions are never surfaced

- **GIVEN** the device endpoint returns an error whose `error_description`
  embeds credential-like text
- **WHEN** the request fails
- **THEN** the raised error carries a fixed message and the embedded text
  appears neither in the message nor in the logs

### Requirement: Device offer defaults and required fields follow RFC 8628

When the device response omits `interval` or `expires_in`, the RFC 8628
defaults (5 and 600 seconds) SHALL apply. A response missing the device
code, user code or verification URL SHALL fail as `invalid_response`.

#### Scenario: Missing interval and expiry fall back to the RFC defaults

- **GIVEN** the device endpoint returns `device_code`, `user_code` and
  `verification_uri` without `interval` or `expires_in`
- **WHEN** the device authorization is requested
- **THEN** the offer reports a 5-second interval and a 600-second expiry

#### Scenario: Missing required fields are rejected

- **GIVEN** a device response without the verification URL
- **WHEN** the device authorization is requested
- **THEN** it fails as `invalid_response` with a fixed message

### Requirement: Token polling returns a typed pending outcome for pending and slow down

Polling the token endpoint (`https://auth.x.ai/oauth2/token`) with the
`urn:ietf:params:oauth:grant-type:device_code` grant SHALL return a typed
pending outcome for `authorization_pending` and `slow_down`, preserving the
difference so callers can widen the interval, and SHALL stop with an error
for `access_denied` and `expired_token`.

#### Scenario: Pending polls keep going, denial stops the flow

- **GIVEN** a poll that answers `authorization_pending`, then `slow_down`,
  then `access_denied`
- **WHEN** each response is processed in order
- **THEN** the first two return pending outcomes with `slow_down` false then
  true, and the third raises an error whose code is `access_denied`

#### Scenario: Expired device code is a terminal error

- **GIVEN** a poll that answers `expired_token`
- **WHEN** the response is processed
- **THEN** the poll raises an error whose code is `expired_token` with a
  fixed message

### Requirement: Poll intervals widen on slow down and tokenless successes fail

The next poll interval SHALL widen by five seconds per observed `slow_down`
response. A non-error poll response without an access token SHALL fail as
`invalid_response`.

#### Scenario: Interval widens per slow down

- **GIVEN** a base interval and a count of observed `slow_down` responses
- **WHEN** the next interval is computed
- **THEN** it equals the base interval plus five seconds per `slow_down`

#### Scenario: Success response without an access token is rejected

- **GIVEN** a poll response without an `error` and without an access token
- **WHEN** the response is processed
- **THEN** the poll fails as `invalid_response` with a fixed message

### Requirement: Refresh preserves the refresh token when the response omits it

Refreshing xAI tokens SHALL POST the `refresh_token` grant with the stored
refresh token, SHALL require an access token in the response, and SHALL
return the previous refresh token whenever the response omits one.

#### Scenario: Rotation is honored when the server rotates

- **GIVEN** a refresh response carrying a new refresh token
- **WHEN** the tokens are refreshed
- **THEN** the result carries the new access and refresh tokens

#### Scenario: Preservation when the server omits the refresh token

- **GIVEN** a refresh response carrying only an access token
- **WHEN** the tokens are refreshed
- **THEN** the result keeps the refresh token that was sent

### Requirement: Rejected refreshes surface allowlisted codes with fixed messages

A rejected refresh token (`invalid_grant`) SHALL surface as its allowlisted
error code with a fixed message, and a refresh call without a stored refresh
token SHALL fail before any network I/O.

#### Scenario: Invalid grant keeps its code and a fixed message

- **GIVEN** a refresh response with error `invalid_grant`
- **WHEN** the tokens are refreshed
- **THEN** the error code is `invalid_grant` and the message is fixed

#### Scenario: Empty refresh token fails fast

- **GIVEN** an empty stored refresh token
- **WHEN** a refresh is requested
- **THEN** it raises before any HTTP call

### Requirement: Token expiry is computed from expires_in in naive UTC

A token result SHALL expose `expires_at` as the naive-UTC instant
`now + expires_in` for a positive `expires_in`, and `None` when the server
omits or zeroes it. The caller's clock (`now`) MAY be injected for
determinism.

#### Scenario: Expiry follows the server lifetime from the injected clock

- **GIVEN** a token response with `expires_in` of 3600 seconds and `now`
  fixed to a known UTC instant
- **WHEN** the tokens are parsed
- **THEN** `expires_at` equals that instant plus 3600 seconds, expressed in
  naive UTC

### Requirement: All exchanges stay behind the egress opt-in guard

Every xAI OAuth exchange SHALL be performed either through a resolved
upstream route or, only with `allow_direct_egress=True`, through the shared
pooled aiohttp session. Calling any exchange without a route and without the
opt-in SHALL fail fast before any network I/O.

#### Scenario: Direct egress without opt-in fails fast

- **GIVEN** no route and no `allow_direct_egress` opt-in
- **WHEN** any xAI OAuth exchange is called
- **THEN** it raises before contacting the network

### Requirement: Errors are fixed and credential-safe

Transport failures (connection, proxy, TLS, read, timeout) SHALL map to the
fixed `transport_error` code and message on both the direct and routed
paths, and logs SHALL record only the exception class name and request id.

#### Scenario: Transport failure carries no proxy credentials

- **GIVEN** a direct-egress POST whose proxy raises with an exception text
  embedding the proxy URL and credentials
- **WHEN** the failure is mapped
- **THEN** the raised error has the `transport_error` code, its message is
  the fixed egress message, and neither the proxy URL nor the credentials
  appear in the message or the logs

### Requirement: Unknown OAuth errors reduce to status codes and fixed messages

OAuth error codes SHALL be matched against an allowlist of fixed messages,
with unknown failures reduced to a status-derived code and a generic fixed
message. Server-provided `error_description` text, URLs and tokens SHALL
never appear in messages, logs or tracebacks.

#### Scenario: Unknown future error code stays generic

- **GIVEN** an error response with an unrecognized error code and HTTP 418
- **WHEN** the failure is mapped
- **THEN** the error code is `http_418` and the message is the generic fixed
  message

### Requirement: Account claims are extracted without exposing the token

The client SHALL decode an xAI JWT payload without signature verification
and return the subject, email, name and expiry claims as typed values with a
naive-UTC expiry.

#### Scenario: Claims are read from a well-formed token

- **GIVEN** a well-formed JWT with `sub`, `email`, `name` and `exp`
- **WHEN** the claims helper runs
- **THEN** it yields the identity claims with a naive-UTC expiry

#### Scenario: Malformed tokens yield empty claims

- **GIVEN** malformed inputs (empty string, missing payload, non-JSON
  payload, wrong claim types)
- **WHEN** the claims helper runs over each input
- **THEN** every input yields empty claims

### Requirement: The token itself is never echoed

The xAI token SHALL never appear in any returned claims value, log line or
error message produced by the client.

#### Scenario: Claims never contain the token

- **GIVEN** a well-formed JWT
- **WHEN** the claims helper runs
- **THEN** no returned field equals the token

### Requirement: The dashboard starts a Grok device onboarding flow

The Grok provider surface SHALL expose `POST
/api/provider-accounts/grok/auth/start` behind the dashboard session,
dashboard admin access, dashboard write access, and preset admin. The route
SHALL open one xAI device authorization, register bounded process-local flow
state, and answer the verification URL, user code, poll interval, offer
lifetime, and an opaque flow id. The device code SHALL stay server-side: no
response, log line, or audit detail carries it.

#### Scenario: Start answers the operator offer

- **GIVEN** a dashboard principal with admin and write access
- **WHEN** the start route is called
- **THEN** the answer carries the verification URL, user code, interval,
  lifetime, and an opaque flow id distinct from the device code

#### Scenario: The device code never leaves the server

- **GIVEN** a started flow
- **WHEN** the response body, captured logs, and audit rows are inspected
- **THEN** none of them contains the device code

### Requirement: Poll and status run one bounded provider poll per call

`POST /api/provider-accounts/grok/auth/poll` and `GET
/api/provider-accounts/grok/auth/status` SHALL run at most one xAI
token-endpoint exchange per request and SHALL report `pending` for
`authorization_pending` and `slow_down`, widening the reported interval by
five seconds per observed `slow_down`. An unknown flow id SHALL answer the
`grok_flow_not_found` envelope, and a blank flow id SHALL answer the generic
`validation_error` envelope.

#### Scenario: Pending polls report an interval that widens on slow down

- **GIVEN** a pending flow whose provider answers `authorization_pending`
  and then `slow_down`
- **WHEN** each poll is answered
- **THEN** the first reports the base interval and the second reports the
  base interval widened by five seconds, both with a pending status

#### Scenario: Concurrent callers share one exchange and outcome

- **GIVEN** two concurrent poll requests for one pending flow
- **WHEN** the first provider exchange succeeds
- **THEN** the second request observes the stored outcome without another provider exchange, write or audit event

#### Scenario: Unknown and blank flow ids answer safe envelopes

- **GIVEN** a poll or status naming a flow id this process never issued, or
  a blank one
- **WHEN** the request is answered
- **THEN** the unknown id answers `grok_flow_not_found` (404) and the blank
  id answers `validation_error` (422)

### Requirement: Transport failures stay retryable pending

A transport failure during a poll SHALL keep the flow `pending` with the
client's fixed transport message so the operator can retry the same flow,
and a later poll of that flow SHALL still be able to complete it.

#### Scenario: A retryable failure does not kill the flow

- **GIVEN** a pending flow whose poll fails with the fixed transport error
- **WHEN** the poll is answered and the same flow is polled again after the
  provider recovers
- **THEN** the first answer is `pending` with the fixed transport message,
  and the later poll completes the flow normally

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

### Requirement: Success is idempotent on repeated polls

Repeated polls of a `success` flow SHALL re-report the stored outcome --
status, account view facts, `created`, and previous state -- without a
provider call, a store write, or a second audit event.

#### Scenario: Repeated success polls are idempotent

- **GIVEN** a flow already turned `success`
- **WHEN** the same flow is polled again
- **THEN** the answer re-reports the stored success and account view with no
  additional provider call, store write, or audit event

### Requirement: Duplicate subjects refuse through the existing onboarding

A subject already onboarded on the `grok` provider under a different account
key SHALL turn the flow terminal `error` with the existing duplicate-identity
refusal naming only the provider and the two account keys, leaving the
existing record and credentials untouched and writing nothing new.

#### Scenario: A manually onboarded subject blocks the device flow

- **GIVEN** a `grok` record onboarded manually under another account key
  carrying the subject
- **WHEN** a device flow completes for the same subject
- **THEN** the flow answers terminal `error` with the duplicate-identity
  message, the manual record is unchanged, and no new record is written

### Requirement: Terminal failures are safe and idempotent

`expired_token` SHALL turn the flow `expired`, `access_denied` SHALL turn it
`denied`, and every other allowlisted provider failure SHALL turn it
`error`, each answering only a fixed credential-safe message. Repeated polls
of a terminal flow SHALL re-report the stored outcome with no provider call.
A pending flow past its device-code deadline SHALL turn `expired` lazily. An
unexpected internal failure SHALL collapse to one fixed message logged with
the exception class name only.

#### Scenario: Provider terminal outcomes stay safe on repeats

- **GIVEN** flows whose provider polls answer `expired_token`,
  `access_denied`, and an unknown status-derived failure
- **WHEN** each poll is answered and then repeated
- **THEN** the statuses are `expired`, `denied`, and `error` with fixed
  safe messages, the repeats re-report them with no provider call, and no
  store row or audit event exists for them

### Requirement: Flow state is in-memory, bounded, and restart-safe by design

Grok device-onboarding flow state SHALL stay process-local memory, separate
from the OpenAI OAuth flow state, holding no database row: a restart loses
pending flows and unknown flow ids answer `grok_flow_not_found`. The store
SHALL be bounded by count and expiry: pending flows past their deadline turn
`expired` lazily, terminal flows are retained only up to a small cap pruned
oldest-first, and a start beyond the pending cap SHALL answer the
`grok_flow_limit_reached` envelope.

#### Scenario: The pending cap refuses further starts

- **GIVEN** the pending-flow cap already reached
- **WHEN** another start is requested
- **THEN** the answer is `grok_flow_limit_reached` (409) and no additional
  flow state is created

#### Scenario: Expiry and terminal pruning keep the store bounded

- **GIVEN** a pending flow past its deadline and more terminal flows than
  the retention cap
- **WHEN** the store is consulted
- **THEN** the stale pending flow reports `expired` without a provider
  call, and the oldest terminal flows beyond the cap are pruned so their
  ids answer `grok_flow_not_found`

### Requirement: The surface audits successful onboarding once and stays out of serving

A completed device onboarding SHALL write exactly one
`grok_provider_account_onboarded` audit event -- once per flow even when
success is re-polled -- carrying the dashboard actor, a `provider_account`
target of the provider key and account key, and identity/lifecycle details
only. Request routing, account selection, model sources, and token-refresh
scheduling remain separate capabilities.

#### Scenario: Success is audited once without credentials

- **GIVEN** a device flow completed successfully
- **WHEN** the audit rows are read after the success poll and after a
  repeated poll
- **THEN** exactly one event exists with the provider/account target and
  identity/lifecycle details, and no token, device code, user code, or
  verification URL appears in any audit detail

### Requirement: Accounts UI drives the Grok device flow safely

The provider accounts section SHALL offer Grok device authorization beside manual onboarding. While pending it SHALL show only the verification URL, user code and expiry, follow server poll intervals including `slow_down`, refresh accounts on success, and support a fresh start after a terminal outcome. Closing or unmounting SHALL cancel timers and invalidate late responses. Neither the flow id nor credentials SHALL be rendered or logged.

#### Scenario: Pending, slow down and success

- **WHEN** the provider answers pending, then slow_down, then success
- **THEN** the UI follows the updated intervals, refreshes the account list and continues to setup when the success includes a saved Grok account and setup information
- **AND** older responses without these facts retain the close-on-success behavior

#### Scenario: Late response after unmount

- **WHEN** a poll resolves after its owning section unmounted
- **THEN** it produces no success callback, toast or state update

#### Scenario: Terminal denial can restart

- **WHEN** authorization is denied
- **THEN** the UI shows the safe error and can start a new flow without reusing the old flow id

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

### Requirement: Operators can review client access from a Grok account

Newly authorized and saved Grok accounts SHALL share a setup view based on current account facts. Only permitted operators SHALL access the key picker. It SHALL distinguish disabled, expired, model-restricted, already assigned and assignable keys. A proposed source addition MUST retain existing assignments, show effective models and require confirmation. The view MUST NOT change key policy on open, selection or cancellation.

#### Scenario: Review an existing key

- **WHEN** an operator selects a key with existing assignments and an exact model allowlist
- **THEN** the operator sees the permitted intersection and a draft adding the Grok source to the previous set
- **AND** only a confirmed edit writes the new set using the reviewed source policy

#### Scenario: Access review after reload

- **WHEN** an operator reopens the account after saving
- **THEN** the current key assignment and model eligibility are read again without repeating sign-in

#### Scenario: Ineligible access

- **WHEN** source discovery is incomplete or an account is inactive
- **THEN** the UI shows the current state without offering an assignment
- **AND** a read-only viewer cannot initiate a mutation

#### Scenario: An account becomes unavailable during review

- **WHEN** a refresh immediately before confirmation cannot verify the same active account, source and public models
- **THEN** the panel discards the proposal, reports the change and does not submit a key update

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

### Requirement: Grok account references match request history

The Grok account list and the request log SHALL display the same local `providerAccountRef` for operators with conversation read and account write permissions. The reference MUST be independent of credentials and personal information. Reauthorization of the same stored row SHALL retain its reference. Deleting and recreating an account SHALL produce a different reference without rewriting historical requests.

#### Scenario: Identify a past attempt

- **WHEN** an operator searches the request log by the reference displayed on an account
- **THEN** the results identify attempts through that local record, including after a credential refresh
- **AND** a principal lacking either permission cannot identify the account from log fields or search totals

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

### Requirement: Grok setup distinguishes renewal progress from manual sign-in

Grok account setup SHALL report a current expired grant's renewal separately from manual sign-in. Only an active account with a matching successful grant observation may show renewal progress. The server SHALL keep expired models unavailable, expose only safe reasons and a UTC retry boundary, and never initiate recovery on read.

#### Scenario: An exchange is in progress or awaiting retry

- **WHEN** a current exchange has been claimed for less than a minute or a temporary HTTP failure has scheduled its one retry
- **THEN** setup reports `syncing` with `accessRecovery` of `renewing` or `retry` respectively, and only the latter includes `retryNotBefore` at the scheduler's earliest permitted time
- **AND** passing that boundary alone does not mean another exchange has started

#### Scenario: Recovery needs operator action

- **WHEN** the current grant is rejected, the retry is exhausted, an exchange is unconfirmed or its claim reaches one minute without a result
- **THEN** setup requires sign-in and identifies the safe outcome; an old attempt cannot override a newer grant or inactive lifecycle
- **AND** renewed access followed by failed catalog discovery presents a catalog action instead
