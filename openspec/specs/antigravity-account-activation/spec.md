## Purpose

Define the proof-gated, provider-scoped activation of an Antigravity account independently of its lifecycle and promo tariff.

## Requirements

### Requirement: Antigravity declares a separate account activation program

The Antigravity provider descriptor SHALL declare the activation program
`antigravity_account_activation` in addition to the existing
`antigravity_promo`, and no other provider descriptor SHALL declare either
program.

#### Scenario: Program declarations stay provider-scoped

- **GIVEN** the declared provider registry
- **WHEN** the activation programs are inspected
- **THEN** only Antigravity declares `antigravity_promo` and
  `antigravity_account_activation`, Gemini declares no activation programs,
  and the two Antigravity programs carry distinct keys

### Requirement: One activation write never touches another axis

Activation of one program SHALL NOT read or write another activation program,
and no activation write SHALL touch the parent account's lifecycle state or
credentials. The parent account row MAY be written only through the guarded
`provider_project_id` metadata stamp; every other activation flow leaves the
stored row exactly as it is.

#### Scenario: Account activation leaves promo and lifecycle untouched

- **GIVEN** a stored Antigravity account with a pre-existing activated promo
  record and an ACTIVE lifecycle state
- **WHEN** the account-activation program is activated
- **THEN** exactly one new activation row exists for
  `antigravity_account_activation`, the promo record stays activated, the
  account lifecycle stays ACTIVE, the stored credentials stay unchanged and
  the only account-row change is the stamped `provider_project_id`

### Requirement: The loadCodeAssist verdict is typed and fail-closed

The `loadCodeAssist` client result SHALL carry a typed verdict with exactly
the values `confirmed`, `missing_project`, `ineligible` and `unknown`, plus
the explicitly named eligibility tier the verdict used. A denial reason
SHALL be present only when the upstream response names exactly one reason
code from the known denial-reason allowlist; upstream free text SHALL never
be echoed.

#### Scenario: Verdict values are closed

- **GIVEN** any well-formed `loadCodeAssist` response payload
- **WHEN** the verdict is computed
- **THEN** it is one of `confirmed`, `missing_project`, `ineligible` or
  `unknown`, and only a known denial-reason code can accompany `ineligible`

#### Scenario: The eligibility tier names what onboarding may request

- **GIVEN** responses naming a paid tier, only a current tier, only a
  default allowed tier, or no tier at all
- **WHEN** the eligibility tier is resolved
- **THEN** it follows that resolution order, it is `None` exactly when the
  verdict carries no explicit tier evidence, and it never falls back to
  `free-tier`

### Requirement: Eligibility proof comes only from explicit upstream evidence

The `confirmed` verdict SHALL require a normalized quota project and an
explicitly named tier: a well-formed `paidTier` id, a well-formed
`currentTier` id, or a default `allowedTiers` entry. The `free-tier`
fallback used to resolve `default_tier` SHALL NOT count as eligibility
evidence.

#### Scenario: Confirmed requires project and explicit tier

- **GIVEN** a response carrying a normalized quota project and an explicit
  paid, current or default-allowed tier id
- **WHEN** the verdict is computed
- **THEN** it is `confirmed` with no denial reason

#### Scenario: Tier evidence without a project is missing_project

- **GIVEN** a response naming an explicit tier but no usable project ID
- **WHEN** the verdict is computed
- **THEN** it is `missing_project`

#### Scenario: The free-tier fallback is not proof

- **GIVEN** a response with no explicit tier evidence at all, so
  `default_tier` resolves to `free-tier` by fallback
- **WHEN** the verdict is computed
- **THEN** it is `unknown`, and an allowed-tiers list without a default
  entry stays `unknown` as well

### Requirement: Upstream rejection markers make the verdict ineligible

A `projectValidationError` marker, or an `ineligibleTiers` block that rejects
this account's tier, carries no usable tier id, or cannot be confidently
ignored under the published upstream rules, SHALL make the verdict
`ineligible`. A rejection naming exactly one allowlisted reason SHALL carry
that reason on the result.

#### Scenario: A verification demand stays ineligible

- **GIVEN** an `ineligibleTiers` entry rejecting this account's tier with
  the reason `VALIDATION_REQUIRED`
- **WHEN** the verdict is computed
- **THEN** the verdict is `ineligible` with denial reason
  `VALIDATION_REQUIRED`

#### Scenario: A rejection of another tier with a known reason is ignorable

- **GIVEN** an `ineligibleTiers` block whose only entry rejects a different,
  well-formed tier id with exactly one known reason code
- **WHEN** the verdict is computed
- **THEN** the block does not lower the verdict, and the remaining evidence
  decides

#### Scenario: Uninterpretable rejection blocks fail closed

- **GIVEN** an `ineligibleTiers` block that is not a list, or whose entries
  carry no usable tier id, an unknown reason code, or a malformed reason
- **WHEN** the verdict is computed
- **THEN** the verdict is `ineligible`

### Requirement: Activation runs only on proven evidence and working probes

The activation service SHALL read exactly one stored Antigravity account and
run the eligibility probe first. A `confirmed` verdict with a project and a
non-empty catalog activates without any onboarding call; every other verdict
is refused or onboarded by the requirements below. The model-catalog probe
SHALL run only on a confirmed verdict and SHALL return a non-empty catalog;
the quota-summary probe SHALL run only when the caller demands it.

#### Scenario: Probe sequence follows the evidence

- **GIVEN** a stored Antigravity account and the default probe
- **WHEN** the probes run with and without the stricter quota demand
- **THEN** an unconfirmed verdict stops before the catalog probe, a
  confirmed verdict runs the catalog probe with the discovered project, and
  the quota probe fires only when demanded

#### Scenario: Credentials exist decrypted only inside the upstream calls

- **GIVEN** an activation flow that decrypted the stored credentials
- **WHEN** the probes and the onboarding run
- **THEN** the plaintext tokens exist only as the probe and onboarding call
  arguments, and the stored row keeps its ciphertext unchanged

#### Scenario: The free-tier fallback is never an onboarding tier

- **GIVEN** a `missing_project` verdict, so explicit tier evidence exists
- **WHEN** the onboarding tier is resolved
- **THEN** it is the explicitly named eligibility tier, never the
  `free-tier` fallback, and a verdict without tier evidence never onboards

### Requirement: An eligible account without a project onboards exactly once behind a durable pending

When the `loadCodeAssist` verdict is `missing_project` on a record that is not
`pending` or `failed`, the service SHALL first move
`antigravity_account_activation` durably to `pending` and only then POST the
`onboardUser` long-running operation once, with the explicitly named
eligibility tier. A completed LRO that returns no project SHALL NOT activate.

#### Scenario: Eligible missing project runs the one-shot onboarding

- **GIVEN** a stored Antigravity account whose `loadCodeAssist` verdict is
  `missing_project` with an explicit tier
- **WHEN** activation runs
- **THEN** the activation record is `pending` before the upstream POST, the
  `onboardUser` endpoint receives exactly one POST, and a project returned by
  the operation continues the activation flow

#### Scenario: A completed LRO without a project never activates

- **GIVEN** the onboarding operation completed without a usable project ID,
  or failed with an ambiguous outcome (an exhausted deadline, a transport
  failure, a malformed or truncated payload, or a transient upstream status)
- **WHEN** the onboarding result is evaluated
- **THEN** the outcome is the typed `pending` result carrying the
  credential-safe client error code, the record stays `pending`, and nothing
  activates

### Requirement: The provisioned project is re-proved before activation

A project ID returned by the onboarding operation SHALL NOT activate on its
own: the service SHALL re-run `loadCodeAssist` with that project as the
requested project and `fetchAvailableModels`, and SHALL activate only when
the re-run verdict is `confirmed`, the reported project equals the
provisioned project and the catalog is non-empty. Any other re-run result or
a probe failure SHALL leave the record `pending` without a second POST.

#### Scenario: The verify probe proves the provisioned project

- **GIVEN** an onboarding that returned a project ID
- **WHEN** the verify probe runs
- **THEN** `loadCodeAssist` is called with the provisioned project and the
  catalog probe runs against it, and activation proceeds only on
  `confirmed` evidence for that exact project with a non-empty catalog

#### Scenario: Unproven verify evidence stays pending

- **GIVEN** a verify probe that reports a different project, a non-confirmed
  verdict, an empty catalog, or fails
- **WHEN** the verify result is evaluated
- **THEN** the record stays `pending`, the outcome names the unproven state
  and no second onboarding POST is made

### Requirement: A pending or failed record reconciles probe-first and never re-POSTs

When the stored activation record is `pending` or `failed`, activation SHALL
run the probes only: proven evidence (a `confirmed` verdict with the project
and a non-empty catalog) moves the record to `activated`, and unproven
evidence leaves the record in its stored state. No reconciliation call SHALL
POST `onboardUser` again.

#### Scenario: A pending record activates through reconciliation

- **GIVEN** a `pending` record whose probes now report a `confirmed` verdict
  with the project and a non-empty catalog
- **WHEN** activation runs again after an earlier ambiguous onboarding
- **THEN** the outcome is `activated`, the onboarding endpoint receives no
  second POST, and the proven project is stamped

#### Scenario: A still-unproven pending record stays pending

- **GIVEN** a `pending` record whose probes still report `missing_project`
  or fail
- **WHEN** activation runs again
- **THEN** the outcome is `pending` or `probe_failed` with `changed=false`,
  the record stays `pending` and no onboarding POST is made

#### Scenario: A failed record stays failed without another POST

- **GIVEN** a `failed` record whose probes still report `missing_project`
- **WHEN** activation runs
- **THEN** the outcome is the typed `onboard_refused` failure, the record
  stays `failed` and no onboarding POST is made

### Requirement: Activation is single-flight per account and program

Concurrent or repeated activation calls for one (account,
`antigravity_account_activation`) pair SHALL be single-flight within the
process: exactly one caller may run the probe-and-onboarding flow, and every
other caller SHALL observe the settled durable state afterwards. A
concurrent call SHALL NOT produce a second `onboardUser` POST.

#### Scenario: A concurrent call waits and observes the settled state

- **GIVEN** an activation whose onboarding is in flight upstream
- **WHEN** a second activation for the same account starts concurrently,
  including through another service instance
- **THEN** it waits for the first caller to settle, observes the resulting
  state (`already_activated` or the reconciled state) and the upstream
  `onboardUser` endpoint has received exactly one POST in total

### Requirement: The proven project is stamped through a guarded metadata write

After the evidence chain proves the project, the service SHALL persist it to
the stored account row through a conditional repository update that applies
only while the row still holds the credential ciphertext the probes ran
against, and the write SHALL touch only the `provider_project_id` column.
When a fresher reimport replaced the credentials while the probes ran, the
write SHALL refuse and the outcome SHALL be the typed `reimport_superseded`
with no activation.

#### Scenario: The stamp touches only the project column

- **GIVEN** a proven activation and no reimport during the probes
- **WHEN** the guarded metadata write runs
- **THEN** the row carries the proven `provider_project_id`, while the
  lifecycle state, the stored credentials and the stored `access_expires_at`
  stay exactly as they were, and no plaintext token is accepted or written

### Requirement: A definite upstream refusal fails the record through the graph

When the onboarding POST is definitively refused upstream -- a rejected
grant, a Terms-of-Service violation, an HTTP 4xx answer or an equivalent
Google RPC status -- the service SHALL return the typed `onboard_refused`
failure carrying only the credential-safe client error code and SHALL move
the record to `failed` along the declared graph. The refusal result and the
movement SHALL NOT carry credential material or upstream free text.

#### Scenario: A definite refusal lands as failed

- **GIVEN** an onboarding POST refused with `PERMISSION_DENIED`, an HTTP 403
  answer, a rejected grant or a Terms-of-Service violation
- **WHEN** the refusal is evaluated
- **THEN** the outcome is `onboard_refused` with the typed error code, the
  record moves `pending` -> `failed` and the stored account is unchanged

### Requirement: Activation writes exactly one program through the activation store

The service SHALL write through the provider activation repository only,
only the `antigravity_account_activation` program, and only along the
declared activation graph. A record the graph refuses on the final move is
reported and stays unchanged.

#### Scenario: A proven account activates only its own program

- **GIVEN** a registered Antigravity account, a confirmed verdict and a
  non-empty catalog probe
- **WHEN** activation runs
- **THEN** the `antigravity_account_activation` record moves to `activated`
  and no other program, provider or lifecycle axis is written

#### Scenario: The record moves through the declared graph only

- **GIVEN** the onboarding-backed flow
- **WHEN** the durable record advances
- **THEN** the moves are exactly `not_activated`/`failed`/`revoked` ->
  `pending` before the onboarding POST, `pending` -> `activated` after the
  proof chain, `pending` -> `failed` on a definite refusal and
  `not_activated`/`pending`/`failed` -> `activated` on proven evidence

#### Scenario: Repeat activation is an idempotent fast path

- **GIVEN** the account-activation record is already `activated`
- **WHEN** activation runs again
- **THEN** the store is read before any probe, the outcome is
  `already_activated` with no write and no upstream call

#### Scenario: A revoked record refuses the final move without even the metadata stamp

- **GIVEN** a revoked activation record and a `confirmed` verdict
- **WHEN** activation runs
- **THEN** the declared graph pre-check refuses the move to `activated`, the
  metadata stamp is withheld and the record stays `revoked`

### Requirement: Refusals and failures write nothing and stay credential-safe

Every refusal SHALL be a typed outcome that leaves the stored account and
the activation record unchanged unless a declared graph move itself is the
outcome. No outcome, error or log line SHALL carry credential material or
upstream free text.

#### Scenario: Unproven evidence never activates

- **GIVEN** a missing account record, or a verdict of `ineligible` or
  `unknown`, or an empty catalog probe on a record that has not onboarded
- **WHEN** activation runs
- **THEN** the outcome names the refusal, no activation row is created and
  the stored account is unchanged

#### Scenario: Probe failure and graph refusal write nothing

- **GIVEN** the probe raises a credential-safe client error, or the stored
  record sits in a state the activation graph refuses to move to
  `activated` (a revoked record)
- **WHEN** activation runs
- **THEN** the outcome names the failure, the activation record keeps its
  stored state and no error message carries credential material

#### Scenario: Ambiguous outcomes stay pending, definite refusals go failed

- **GIVEN** an onboarding that ended ambiguously, or one that upstream
  definitively refused
- **WHEN** the onboarding outcome is evaluated
- **THEN** an ambiguous outcome keeps the record `pending` without a second
  POST, and a definite refusal moves it to `failed` through the declared
  graph with only the credential-safe client error code on the result

#### Scenario: Results and logs stay credential-safe end to end

- **GIVEN** an activation flow that decrypted the stored credentials for the
  probe and onboarding calls
- **WHEN** the outcome, its `repr`/string form and the service log lines are
  inspected
- **THEN** none of them contains the access token, the refresh token or
  upstream operation names beyond the typed protocol identifiers

### Requirement: The operator API exposes account activation behind dashboard admin and write access

The dashboard router SHALL expose account activation under
`POST /api/provider-accounts/antigravity/activation/{account_key}`. The
route SHALL require dashboard admin and write access and SHALL run the real
`AntigravityAccountActivationService` over request-scoped repositories with
the injected probe and onboarding seams, keeping every other provider,
program and axis untouched.

#### Scenario: Activation over HTTP activates the proven account

- **GIVEN** a stored Antigravity account, an operator with admin and write
  access and a probe proving eligibility, project and a non-empty catalog
- **WHEN** the activation endpoint is called
- **THEN** the response carries the `activated` outcome with `changed=true`,
  the `antigravity_account_activation` record is `activated` in the store,
  the proven project is stamped through the guarded metadata write and no
  other program or lifecycle axis is written

#### Scenario: The route requires admin and write access

- **GIVEN** a caller without admin access or without write access
- **WHEN** the activation endpoint is called
- **THEN** the answer is the surface's safe permission envelope, no probe
  or onboarding call runs, and no store write or audit event happens

### Requirement: A missing account and a graph-refused activation answer the safe envelopes

A missing account SHALL answer the surface's safe not-found envelope
without a write, metadata stamp or audit event. A move the declared
activation graph refuses SHALL answer the surface's safe conflict envelope,
and the record SHALL keep its stored state.

#### Scenario: An absent account answers the safe not-found envelope

- **GIVEN** no stored account under the addressed key
- **WHEN** the activation endpoint is called
- **THEN** the answer is the surface's safe not-found envelope and no
  activation record, metadata write or audit event happens

#### Scenario: A graph-refused activation answers the safe conflict envelope

- **GIVEN** an activation record whose stored state the declared graph
  refuses to move to `activated` (a `revoked` record)
- **WHEN** the activation endpoint is called with proven evidence
- **THEN** the answer is the surface's safe conflict envelope, the record
  keeps its stored state and the refusal is audited with `changed=false`

### Requirement: Activation responses carry outcome facts only

Activation responses SHALL contain only the typed outcome, `changed`, the
allowlisted denial reason and the catalog count. They SHALL NOT contain a
project id, tier, verdict, client error code, credential or raw upstream
material, and every typed refusal SHALL render as its typed outcome with
`changed=false` instead of a success.

#### Scenario: Responses render outcome facts only

- **GIVEN** any activation answer over HTTP
- **WHEN** the response body is rendered
- **THEN** it carries exactly the outcome fields above and no credential,
  project-id, tier, verdict or raw upstream material appears in any
  response, log or audit row

#### Scenario: A typed refusal is never presented as success

- **GIVEN** an ineligible, unknown, pending or probe-failed activation
- **WHEN** the activation endpoint answers
- **THEN** the response keeps the typed refusal outcome with `changed=false`
  and no write or response names the activation as successful

### Requirement: Activation audit rows carry identity and outcome facts only

Each completed activation request SHALL write exactly one audit event whose
details carry only the provider, program, outcome and changed facts next to
the principal identity. A denied caller SHALL write no audit event, and no
audit row SHALL carry credential or raw upstream material.

#### Scenario: Each request audits exactly one identity-plus-outcome event

- **GIVEN** activation calls by a named principal
- **WHEN** the requests complete
- **THEN** exactly one audit event per completed request exists, naming the
  principal and exactly the provider, program, outcome and changed facts

#### Scenario: Access-denied requests audit nothing

- **GIVEN** a caller without admin or write access
- **WHEN** the activation endpoint is called
- **THEN** the answer is the safe permission envelope and no audit event or
  store write happens

### Requirement: The dashboard row exposes an explicit write-gated account-activation action

The accounts table SHALL offer an explicit `Activate Antigravity` action on
Antigravity rows only, behind dashboard write access, and SHALL invoke
`POST /api/provider-accounts/antigravity/activation/{account_key}` only when
the operator clicks it. The action SHALL stay disabled while its own request
is in flight for that row, other providers SHALL render no such action, and
no activation SHALL run automatically on render, filtering or polling.

#### Scenario: A write-enabled operator activates one row

- **GIVEN** an Antigravity row and a principal with write access
- **WHEN** the operator clicks the activation action
- **THEN** exactly one activation request for that account key fires, the
  action stays disabled until the request settles, and the activation
  badges refresh through the shared provider-account invalidation

#### Scenario: Without write access the action cannot start activation

- **GIVEN** a principal with read access only
- **WHEN** the accounts table renders an Antigravity row
- **THEN** the activation action is disabled and no activation request fires

#### Scenario: No activation runs without an operator click

- **WHEN** the table renders, filters or refetches accounts
- **THEN** no activation request is sent and no dialog or popup is opened

### Requirement: The dashboard renders typed activation outcomes without rewriting them into success

The dashboard SHALL present the `activated` and `already_activated` outcomes
as the only successes and SHALL present every other typed outcome
(`pending`, `eligibility_refused`, `catalog_refused`, `probe_failed`,
`onboard_refused`, `reimport_superseded`) and every safe error envelope as a
non-success warning or error. The rendering SHALL carry only the typed
outcome label or the safe envelope message -- never credential, upstream or
envelope-internal material.

#### Scenario: A successful activation is the only success

- **WHEN** the activation endpoint answers `activated` or `already_activated`
- **THEN** the dashboard confirms success, refreshes the activation badges
  and leaves the action usable

#### Scenario: Pending and refusal outcomes are shown as non-successes

- **GIVEN** a `pending`, `eligibility_refused`, `catalog_refused`,
  `probe_failed`, `onboard_refused` or `reimport_superseded` outcome
- **WHEN** the response arrives
- **THEN** the dashboard names the typed outcome as a warning, shows no
  success confirmation, refreshes the badges and re-enables the action for
  another operator-initiated attempt

#### Scenario: Errors carry the safe envelope text only

- **WHEN** the activation request fails with a safe error envelope
- **THEN** the dashboard shows that safe message (or a fixed fallback), no
  success confirmation appears, and the stored activation state is
  unchanged
