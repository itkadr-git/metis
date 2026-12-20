## Purpose

Define the credential-safe GitHub Copilot device-onboarding surface, its bounded
process-local flow state, proof-gated persistence, and operator-facing outcomes.
Request serving is a separate capability and requires a separate decision.

## Requirements

### Requirement: The dashboard starts a Copilot device onboarding flow

The Copilot provider surface SHALL expose `POST
/api/provider-accounts/copilot/auth/start` behind the dashboard session,
dashboard admin access, dashboard write access, and preset admin. The route
SHALL open one GitHub device authorization, register bounded process-local
flow state, and answer the verification URL, user code, poll interval, offer
lifetime, and an opaque flow id. The device code SHALL stay server-side: no
response, log line, or audit detail carries it.

#### Scenario: Start answers the operator offer

- **GIVEN** a dashboard principal with admin and write access and an account
  key
- **WHEN** the start route is called
- **THEN** the answer carries the verification URL, user code, interval,
  lifetime, and an opaque flow id distinct from the device code, and one
  pending flow exists keyed by the supplied account key

#### Scenario: The device code never leaves the server

- **GIVEN** a started flow
- **WHEN** the response body, captured logs, and audit rows are inspected
- **THEN** none of them contains the device code

### Requirement: The start account key is operator-supplied

The start request SHALL carry the stable opaque account key the account is
stored under, and no request or response field on this surface SHALL name an
identity subject. A blank account key SHALL answer the generic
`validation_error` envelope before any upstream call, and the stored account
key SHALL equal the operator-supplied value exactly.

#### Scenario: A blank account key is refused before any upstream call

- **GIVEN** a start request whose account key is blank
- **WHEN** the request is answered
- **THEN** the generic `validation_error` envelope is returned, no GitHub
  call runs, and no flow state is created

#### Scenario: The stored identity is the operator-supplied key

- **GIVEN** a start request carrying an account key
- **WHEN** the flow completes
- **THEN** the stored record is keyed by the operator-supplied value exactly
  and no identity subject is recorded

### Requirement: Poll and status run one bounded GitHub poll per call

`POST /api/provider-accounts/copilot/auth/poll` and `GET
/api/provider-accounts/copilot/auth/status` SHALL run at most one GitHub
token-endpoint exchange per request and SHALL report `pending` for
`authorization_pending` and `slow_down`, widening the reported interval by
five seconds per observed `slow_down`. An unknown flow id SHALL answer the
`copilot_flow_not_found` envelope, and a blank flow id SHALL answer the
generic `validation_error` envelope.

#### Scenario: Pending polls report an interval that widens on slow down

- **GIVEN** a pending flow whose provider answers `authorization_pending`
  and then `slow_down`
- **WHEN** each poll is answered
- **THEN** the first reports the base interval and the second reports the
  base interval widened by five seconds, both with a pending status

#### Scenario: Concurrent callers share one exchange and outcome

- **GIVEN** two concurrent poll requests for one pending flow
- **WHEN** the first provider exchange succeeds through proof and
  persistence
- **THEN** the second request observes the stored outcome without another
  provider exchange, write, or audit event

#### Scenario: Unknown and blank flow ids answer safe envelopes

- **GIVEN** a poll or status naming a flow id this process never issued, or
  a blank one
- **WHEN** the request is answered
- **THEN** the unknown id answers `copilot_flow_not_found` (404) and the
  blank id answers `validation_error` (422)

### Requirement: Concurrent polls of distinct flows stay independent

The per-flow poll lock SHALL serialize completion of one flow. Provider
exchanges, session proof and persistence SHALL NOT hold the shared flow-store
lock, so concurrent polls of distinct flows proceed independently.

#### Scenario: A pending proof does not block another flow

- **GIVEN** one flow whose Copilot session proof is still pending
- **WHEN** another pending flow is polled
- **THEN** its GitHub token exchange proceeds before the first proof finishes,
  and both flows can complete and persist their own account

### Requirement: Transport failures stay retryable pending

A transport failure during a GitHub token poll SHALL keep the flow `pending`
with the client's fixed transport message so the operator can retry the same
flow, and a later poll of that flow SHALL still be able to complete it.

#### Scenario: A retryable failure does not kill the flow

- **GIVEN** a pending flow whose poll fails with the fixed transport error
- **WHEN** the poll is answered and the same flow is polled again after the
  provider recovers
- **THEN** the first answer is `pending` with the fixed transport message,
  and the later poll completes the flow normally

### Requirement: The Copilot session exchange proves access before persistence

On a durable GitHub token the flow SHALL exchange the Copilot session token
exactly once as proof of access before any store write. A failed proof SHALL
turn the flow terminal `error` with the client's fixed credential-safe
message, leave the store unchanged, and write no audit event.

#### Scenario: A failed proof writes nothing

- **GIVEN** a token poll that succeeded and a session exchange that fails
- **WHEN** the poll is answered and repeated
- **THEN** the flow is terminal `error` with the fixed safe message, the
  store holds no new row, and no audit event exists

#### Scenario: A passed proof precedes the only store write

- **GIVEN** a token poll and a session exchange that both succeed
- **WHEN** the poll is answered
- **THEN** the session exchange happened exactly once before the store write
  and exactly one store row results

### Requirement: Success persists only the durable GitHub token under the operator account key

A completed flow SHALL persist the durable GitHub user token as the access
credential with no refresh token (the Copilot descriptor's optional refresh
profile) and no identity subject, keyed by exactly the account key the
operator supplied at start. Repeating the same account key SHALL update the
one stored record through the existing idempotent onboarding path. The
account key SHALL NOT be derived from the device code, the token, or the
session metadata.

#### Scenario: First success lands one profile-optional record

- **GIVEN** a pending flow whose poll returns the durable GitHub token and
  whose proof exchange succeeds
- **WHEN** the poll completes
- **THEN** the store holds exactly one `github_copilot` record keyed by the
  operator-supplied account key whose access credential decrypts to the
  durable token, with no refresh credential and no identity subject

#### Scenario: Reimporting the same account key updates one record

- **GIVEN** a stored record onboarded earlier under an account key
- **WHEN** a fresh device flow completes for the same account key
- **THEN** the store still holds exactly one record for the pair, and the
  answer reports that no record was created together with the previous
  lifecycle state

### Requirement: The Copilot session token is never stored or rendered

The Copilot session token value SHALL NOT be persisted, returned, or logged.
Only the session's expiry instant and its positive refresh hint SHALL be
reported, as safe metadata on the success answer. The Copilot API endpoint
base and any raw upstream payload SHALL have no field on any response
schema.

#### Scenario: Success answers metadata only

- **GIVEN** a completed flow whose proof exchange returned a session token
  with an expiry and a refresh hint
- **WHEN** the success answer, captured logs, stored ciphertext columns, and
  audit rows are inspected
- **THEN** the answer reports the expiry instant and refresh hint, and the
  session token value appears on none of these surfaces

### Requirement: Success is idempotent on repeated polls

Repeated polls of a `success` flow SHALL re-report the stored outcome --
status, account view facts, `created`, previous state, and session metadata
-- without a provider call, a store write, or a second audit event.

#### Scenario: Repeated success polls are idempotent

- **GIVEN** a flow already turned `success`
- **WHEN** the same flow is polled again
- **THEN** the answer re-reports the stored success and account view with no
  additional provider call, store write, or audit event

### Requirement: Terminal failures are safe and idempotent

`expired_token` SHALL turn the flow `expired`, `access_denied` SHALL turn it
`denied`, and every other provider failure SHALL turn it `error`, each
answering only a fixed credential-safe message. Repeated polls of a terminal
flow SHALL re-report the stored outcome with no provider call. A pending
flow past its device-code deadline SHALL turn `expired` lazily. An
unexpected internal failure SHALL collapse to one fixed message logged with
the exception class name only.

#### Scenario: Provider terminal outcomes stay safe on repeats

- **GIVEN** flows whose provider polls answer `expired_token`,
  `access_denied`, and an unknown status-derived failure
- **WHEN** each poll is answered and then repeated
- **THEN** the statuses are `expired`, `denied`, and `error` with fixed
  safe messages, the repeats re-report them with no provider call, and no
  store row or audit event exists for them

### Requirement: Flow state stays in its own process-local store

Copilot device-onboarding flow state SHALL stay process-local memory in its
own store, separate from the OpenAI OAuth flow state and the Grok
device-flow store, holding no database row. A restart loses pending flows,
and unknown flow ids answer `copilot_flow_not_found`.

#### Scenario: The pending cap refuses further starts

- **GIVEN** the pending-flow cap already reached
- **WHEN** another start is requested
- **THEN** the answer is `copilot_flow_limit_reached` (409) and no
  additional flow state is created

#### Scenario: Restart loss answers not-found

- **GIVEN** a flow id issued before a process restart
- **WHEN** the flow is polled or read
- **THEN** the answer is `copilot_flow_not_found` (404)

### Requirement: The flow store is bounded by count and expiry

Pending flows past their device-code deadline SHALL turn `expired` lazily,
terminal flows SHALL be retained only up to a small cap pruned oldest-first,
and a start beyond the pending cap SHALL answer the
`copilot_flow_limit_reached` envelope without creating flow state.

#### Scenario: The pending cap refuses further starts

- **GIVEN** the pending-flow cap already reached
- **WHEN** another start is requested
- **THEN** the answer is `copilot_flow_limit_reached` (409) and no
  additional flow state is created

#### Scenario: Expired pending flows turn terminal lazily

- **GIVEN** a pending flow past its device-code deadline
- **WHEN** the flow is polled
- **THEN** the answer is terminal `expired` with the fixed safe message and
  no provider call runs

### Requirement: The Copilot onboarding surface is access-gated and audited

Each completed Copilot onboarding SHALL write one
`copilot_provider_account_onboarded` audit event carrying the dashboard
actor, the provider/account-key target, and identity/lifecycle details only.
A request refused before a mutation SHALL write no audit event, and a
principal without dashboard admin or write access SHALL receive the
permission envelope (403) with no upstream call and no write.

#### Scenario: Refused requests leave no audit event

- **GIVEN** a principal without dashboard admin or write access
- **WHEN** the start, poll, or status route is called
- **THEN** the answer is the permission envelope (403), no upstream call
  runs, nothing is written, and no audit event is recorded

#### Scenario: Completed onboardings are audited

- **GIVEN** a dashboard principal with admin and write access
- **WHEN** an onboarding completes
- **THEN** one audit event is recorded with the pair as target and the
  provider, account key, created flag, and previous state as details

### Requirement: The onboarding surface serves no model requests

The Copilot onboarding surface SHALL expose only the start, poll, and status
routes: no route on this surface SHALL serve, proxy, or route a model
request. Wiring Copilot accounts into request serving requires a separate
decision on the shared-pool/deployment conditions.

#### Scenario: The surface is onboarding-only

- **GIVEN** the registered Copilot onboarding routes
- **WHEN** the application's route inventory is inspected
- **THEN** the surface contains exactly the start, poll, and status routes
  and no request-serving path
