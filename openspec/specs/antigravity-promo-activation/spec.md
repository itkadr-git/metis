## Purpose

Define the operator-assisted Antigravity promo workflow, independent of account lifecycle and account activation.

## Requirements

### Requirement: Starting a promo creates a pending record and returns only the official plans URL

The promo workflow SHALL move the `antigravity_promo` record to `pending`
through `ProviderActivationRepository` when the stored Antigravity account
exists, and the start result SHALL carry exactly one external reference:
the official Google One plans URL
`https://one.google.com/about/google-ai-plans/`. Start SHALL make no
upstream call, SHALL issue no other URL variant, and an already-activated
promo SHALL answer `already_activated` without a write.

#### Scenario: Start creates the pending record

- **GIVEN** a stored Antigravity account with no promo record
- **WHEN** the promo is started
- **THEN** the `antigravity_promo` record moves to `pending`, the result
  carries the official Google One plans URL exactly as published, and no
  probe runs

#### Scenario: Restarting a pending promo re-issues the same URL

- **GIVEN** the promo record is already `pending`
- **WHEN** the promo is started again
- **THEN** the same official URL is returned with no store write and
  exactly one promo record remains

#### Scenario: An activated promo does not restart

- **GIVEN** the promo record is `activated`
- **WHEN** the promo is started
- **THEN** the outcome is `already_activated`, no URL is issued and the
  record stays `activated`

### Requirement: Completion requires operator confirmation and probe-proven entitlement

Completing a promo SHALL require an explicit typed operator confirmation
naming the `antigravity_promo` program, exactly the account being
completed, and a non-empty operator; an optional campaign reference MAY
accompany it. The service SHALL then prove the effective Antigravity
entitlement through the injected probe seam: a confirmed eligibility
verdict plus a non-empty model catalog. Only both facts SHALL move the
record to `activated`.

#### Scenario: Both factors activate the promo

- **GIVEN** a pending promo record, a valid operator confirmation and a
  probe returning a confirmed verdict with a non-empty catalog
- **WHEN** the promo is completed
- **THEN** the `antigravity_promo` record moves to `activated`, no other
  activation program is written, and the account lifecycle and stored
  credentials stay unchanged

#### Scenario: A missing or mismatched confirmation is refused

- **GIVEN** no confirmation, or one naming another program, another
  account, no operator, or an overlong campaign reference
- **WHEN** the promo is completed
- **THEN** the outcome is `confirmation_refused`, no probe runs and the
  promo record keeps its stored state

#### Scenario: Completing a promo that was never started is refused

- **GIVEN** a stored account whose promo record is absent, `failed` or
  `revoked`
- **WHEN** the promo is completed with a valid confirmation
- **THEN** the outcome is `promo_not_started`, no probe runs and the
  record keeps its stored state

### Requirement: Confirmed membership without entitlement stays pending without re-redemption

When the operator confirmation stands but the entitlement has not appeared
upstream -- an unconfirmed verdict, or a confirmed verdict with an empty
catalog -- the outcome SHALL be `entitlement_pending`: the record SHALL
stay `pending`, no new plans URL SHALL be issued, no `failed` state SHALL
be written, and a later completion SHALL be able to activate without a new
start.

#### Scenario: An unconfirmed entitlement keeps the promo pending

- **GIVEN** a pending promo record, a valid confirmation and a probe
  returning `missing_project`, `ineligible` or `unknown`
- **WHEN** the promo is completed
- **THEN** the outcome is `entitlement_pending` with the probe facts, the
  record stays `pending` and no redemption URL is issued

#### Scenario: A confirmed membership with an empty catalog stays pending

- **GIVEN** a pending promo record, a valid confirmation and a probe
  returning a confirmed verdict with an empty catalog
- **WHEN** the promo is completed
- **THEN** the outcome is `entitlement_pending` and the record stays
  `pending`

#### Scenario: A later completion activates without a new start

- **GIVEN** a promo left `pending` by an earlier `entitlement_pending`
  completion
- **WHEN** the promo is completed again and the probe now returns a
  confirmed verdict with a non-empty catalog
- **THEN** the record moves to `activated` without any new start step

### Requirement: Refusals, failures and repeats write nothing and stay credential-safe

Every non-activation completion SHALL be a typed outcome that creates no
write and runs no probe when the fast path applies: a missing account, a
confirmation refusal, a promo never started, a probe failure (record kept
`pending`), an already-activated record, or a move the declared activation
graph refuses. No outcome or error SHALL carry credential, cookie, payment
or raw upstream material, and the optional campaign reference SHALL be
echoed on the result only -- never persisted.

#### Scenario: Probe failure keeps the promo pending

- **GIVEN** a pending promo record, a valid confirmation and a probe that
  raises a credential-safe client error
- **WHEN** the promo is completed
- **THEN** the outcome is `probe_failed`, the record stays `pending` and
  no error carries credential material

#### Scenario: Repeat completion after activation is an idempotent fast path

- **GIVEN** an `activated` promo record
- **WHEN** the promo is completed again with a valid confirmation
- **THEN** the outcome is `already_activated` with no probe call and no
  store write

#### Scenario: A revoked promo requires a new start before completion

- **GIVEN** a `revoked` promo record
- **WHEN** the promo is completed with a valid confirmation
- **THEN** the outcome is `promo_not_started` and the record stays
  `revoked`; a subsequent start uses the declared graph's `revoked ->
  pending` restart move and completion can then activate

### Requirement: The promo workflow stays isolated from every other axis

The promo workflow SHALL write only the `antigravity_promo` program for
the Antigravity provider through `ProviderActivationRepository`, and SHALL
NOT read or write the `antigravity_account_activation` program, the parent
account's lifecycle state, credentials or metadata, or any other provider
-- including Gemini on the same Google identity.

#### Scenario: Completing a promo leaves the account activation and Gemini untouched

- **GIVEN** a stored Antigravity account with an activated
  `antigravity_account_activation` record and a Gemini account under the
  same account key
- **WHEN** the promo workflow starts and completes the promo
- **THEN** exactly the `antigravity_promo` record moved to `activated`,
  the account-activation record keeps its state, both lifecycle rows and
  all stored credentials stay unchanged, and the promo program remains
  undeclared on Gemini

### Requirement: The operator API exposes promo start and complete behind dashboard admin and write access

The dashboard router SHALL expose promo start/complete under
`/api/provider-accounts/antigravity/promo/{account_key}`. Both routes SHALL
require admin+write access, run the real service with the injected probe, and
map a missing account to safe not-found without a write or audit event.

#### Scenario: Start over HTTP creates the pending record

- **GIVEN** a stored Antigravity account and an operator with admin and
  write access
- **WHEN** the start endpoint is called
- **THEN** the response carries the `pending` outcome, `changed=true` and
  the official Google One plans URL only, the `antigravity_promo` record is
  `pending` in the store, and no probe runs

#### Scenario: An absent account answers the safe not-found envelope

- **GIVEN** no stored account under the addressed key
- **WHEN** either promo endpoint is called
- **THEN** the answer is the surface's safe not-found envelope and no
  activation record or audit event is written

### Requirement: Completion takes the explicit confirmation and operator identity from the principal

Complete SHALL accept explicit `confirmed: true` and an optional campaign
reference. It SHALL build confirmation from the URL account and principal
identity (username, actor, implicit admin), never client-supplied operator,
account or program. Missing confirmation SHALL return `confirmation_refused`
without a probe or write.

#### Scenario: An explicit confirmation with principal identity completes

- **GIVEN** a pending promo, a probe-proven entitlement and a body with
  `confirmed: true`
- **WHEN** the complete endpoint is called
- **THEN** the typed confirmation names the principal-derived operator and
  exactly the account from the URL, the record moves to `activated` and the
  campaign reference is echoed on the response only

#### Scenario: A missing explicit confirmation refuses without a probe

- **GIVEN** a pending promo and a body without `confirmed: true`
- **WHEN** the complete endpoint is called
- **THEN** the response carries the `confirmation_refused` outcome, the
  record keeps its stored state and no probe call or write happens

### Requirement: Promo responses and audit rows carry outcome facts only

Promo responses and audit details SHALL contain only outcome, changed,
official URL, campaign reference, allowlisted denial reason and catalog count.
They SHALL NOT contain project/tier/verdict, credentials, payment or raw
upstream material. Each completed request SHALL write one audit event with
the principal actor and identity/outcome only; access denials write none.

#### Scenario: Responses render outcome facts only

- **GIVEN** any promo start or complete answer over HTTP
- **WHEN** the response body is rendered
- **THEN** it carries exactly the outcome fields above and no credential,
  project-id, payment or raw upstream material appears in any response,
  log or audit row

#### Scenario: Each request audits exactly one identity-plus-outcome event

- **GIVEN** promo start and complete calls by a named principal
- **WHEN** the requests complete
- **THEN** exactly one audit event per request exists, naming the
  principal and the provider, program, outcome and changed facts, and no
  campaign reference is recorded

#### Scenario: Access-denied requests audit nothing

- **GIVEN** a caller without admin or write access
- **WHEN** a promo endpoint is called
- **THEN** the answer is the safe permission envelope and no audit event or
  store write happens

### Requirement: The promo dialog runs start, confirmation and completion only on operator actions

Antigravity rows SHALL offer write-gated `Activate promo tariff`. Opening the
dialog SHALL have no side effects. Start SHALL fire only on click, and the
returned official plans URL SHALL appear unchanged as an external link. No
cookie, payment or purchase artifact SHALL be stored.

#### Scenario: Opening the dialog starts nothing

- **GIVEN** an Antigravity row and a write-enabled operator
- **WHEN** the operator opens the promo dialog
- **THEN** no start request has fired, nothing opens automatically, and the
  dialog offers the start step

#### Scenario: Start renders the official URL as an external link

- **WHEN** the operator clicks start and the response carries the official
  plans URL
- **THEN** the dialog renders exactly that URL as an external link, the
  promo badge refreshes to `pending`, and no other URL variant is rendered

#### Scenario: The action is write-gated

- **GIVEN** a principal without write access
- **WHEN** the accounts table renders an Antigravity row
- **THEN** the promo action is disabled and no dialog opens

### Requirement: The operator confirms exactly this promo on exactly this account, and completion reports typed outcomes

Complete SHALL require explicit confirmation of the current account and MAY
carry a bounded campaign reference. Only `activated` and `already_activated`
are successes. `entitlement_pending` keeps the dialog pending with the plans
URL and permits another completion without a new start; every other outcome
or safe error renders as non-success.

#### Scenario: Completion requires the explicit confirmation

- **GIVEN** a started promo whose confirmation for this account is not given
- **WHEN** the operator has not confirmed
- **THEN** the complete control stays disabled and no complete request fires

#### Scenario: A confirmed completion activates and refreshes the badge

- **WHEN** the operator confirms this account's promo and completes with a
  probe-proven entitlement, optionally naming a campaign reference
- **THEN** the request carries `confirmed: true` and the optional campaign
  reference, the dialog reports success and closes, and the promo badge
  refreshes to `activated`

#### Scenario: Entitlement pending keeps the flow pending without a new start

- **GIVEN** a confirmed completion answered `entitlement_pending`
- **WHEN** the dialog renders the outcome
- **THEN** the dialog stays open in its pending state with the official
  plans URL visible, reports no success, and the operator can complete
  again later without any new start request

#### Scenario: Typed refusals and errors never present success

- **GIVEN** a `confirmation_refused`, `promo_not_started`, `probe_failed`
  or `activation_graph_refused` outcome, or a safe error envelope
- **WHEN** the dialog renders it
- **THEN** it shows the typed outcome label or the safe envelope message
  with no success confirmation, and no cookie, payment or campaign material
  is stored beyond echoing the operator-typed reference in the request
