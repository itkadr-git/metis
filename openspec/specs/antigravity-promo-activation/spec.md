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
