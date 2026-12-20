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
and no activation write SHALL touch the parent account's lifecycle state,
credentials or metadata.

#### Scenario: Account activation leaves promo and lifecycle untouched

- **GIVEN** a stored Antigravity account with a pre-existing activated promo
  record and an ACTIVE lifecycle state
- **WHEN** the account-activation program is activated
- **THEN** exactly one new activation row exists for
  `antigravity_account_activation`, the promo record stays activated, the
  account lifecycle stays ACTIVE, and the stored credentials stay unchanged

### Requirement: The loadCodeAssist verdict is typed and fail-closed

The `loadCodeAssist` client result SHALL carry a typed verdict with exactly
the values `confirmed`, `missing_project`, `ineligible` and `unknown`. A
denial reason SHALL be present only when the upstream response names exactly
one reason code from the known denial-reason allowlist; upstream free text
SHALL never be echoed.

#### Scenario: Verdict values are closed

- **GIVEN** any well-formed `loadCodeAssist` response payload
- **WHEN** the verdict is computed
- **THEN** it is one of `confirmed`, `missing_project`, `ineligible` or
  `unknown`, and only a known denial-reason code can accompany `ineligible`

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

The activation service SHALL read exactly one stored Antigravity account,
decrypt its credentials only for the probe call, and run the eligibility
probe first. The model-catalog probe SHALL run only on a confirmed verdict
and SHALL return a non-empty catalog for activation; the quota-summary probe
SHALL run only when the caller demands the stricter check. No upstream
onboarding or provisioning call SHALL exist in this path.

#### Scenario: Probe sequence follows the evidence

- **GIVEN** a stored Antigravity account and the default probe
- **WHEN** the probes run with and without the stricter quota demand
- **THEN** an unconfirmed verdict stops before the catalog probe, a
  confirmed verdict runs the catalog probe with the discovered project, and
  the quota probe fires only when demanded

### Requirement: Activation writes exactly one program through the activation store

The service SHALL write through `ProviderActivationRepository` only, only the
`antigravity_account_activation` program, and only to `activated` along the
declared activation graph.

#### Scenario: A proven account activates only its own program

- **GIVEN** a registered Antigravity account, a confirmed verdict and a
  non-empty catalog probe
- **WHEN** activation runs
- **THEN** the `antigravity_account_activation` record moves to `activated`
  and no other program, provider or lifecycle axis is written

#### Scenario: Repeat activation is an idempotent fast path

- **GIVEN** the account-activation record is already `activated`
- **WHEN** activation runs again
- **THEN** the store is read before any probe, the outcome is
  `already_activated` with no write and no upstream call

### Requirement: Refusals and failures write nothing and stay credential-safe

Every refusal SHALL be a typed outcome: a missing account record, an
unproven verdict, an empty catalog, a probe failure, or a record the
activation graph refuses to move SHALL create no activation row and leave the
stored account unchanged, and no outcome or error SHALL carry credential
material.

#### Scenario: Unproven evidence never activates

- **GIVEN** a missing account record, or a verdict of `missing_project`,
  `ineligible` or `unknown`, or an empty catalog probe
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
