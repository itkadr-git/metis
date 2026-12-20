## 1. Activation program

- [x] 1.1 Add `ActivationProgram.ANTIGRAVITY_ACCOUNT_ACTIVATION` and declare
  it on the Antigravity provider descriptor only, keeping
  `ANTIGRAVITY_PROMO` declared and separate.

## 2. Eligibility verdict

- [x] 2.1 Add `AntigravityEligibilityVerdict` (confirmed, missing_project,
  ineligible, unknown) plus the allowlisted denial reason to the typed
  `loadCodeAssist` result.
- [x] 2.2 Compute the verdict from explicit evidence only: the
  `projectValidationError` marker, the `ineligibleTiers` block with the
  upstream denial-reason allowlist and ignore rules, well-formed
  paid/current/default tier ids, and the normalized quota project -- never
  the `free-tier` fallback.

## 3. Probe and service

- [x] 3.1 Add the probe options/evidence types and the default probe that
  runs `loadCodeAssist`, then `fetchAvailableModels` only on a confirmed
  verdict, then `retrieveUserQuotaSummary` only when demanded.
- [x] 3.2 Add `AntigravityAccountActivationService`: read-only account use,
  typed outcomes for missing account / unproven verdict / empty catalog /
  probe failure / graph refusal / already-activated, and the single
  `antigravity_account_activation` write through
  `ProviderActivationRepository`.

## 4. Tests

- [x] 4.1 Verdict coverage on fake HTTP responses: confirmed evidence,
  missing project, unknown (including the `free-tier` fallback trap),
  ineligible markers, `VALIDATION_REQUIRED`, snake_case variants, ignorable
  and uninterpretable rejection blocks.
- [x] 4.2 Probe coverage: catalog only on confirmed, quota only when
  demanded, probe failure propagation.
- [x] 4.3 Service coverage on the isolated store: activation writes only the
  account-activation program; missing/unknown/ineligible/empty-catalog never
  activate; promo, lifecycle and Gemini untouched; credential-safe results.
