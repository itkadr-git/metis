# Design

## Context

The HTTP client either preserves the provider frame or normalizes it into `response.failed` with a marked local fallback ID. The stream engine currently recognizes only a literal `model_not_found` at the replay gate and when retaining the terminal failure.

## Goals / Non-Goals

**Goals:** Share one narrow entitlement decision across ordinary and post-refresh attempts. Keep the existing account selector, owner checks, stream cleanup and reservation lifecycle.

**Non-Goals:** Changing HTTP status error classification, WebSocket policy, model aliases, subscription eligibility or account health policy.

## Decisions

- Use the exact requested-model matcher for legacy stream rejections. Never use the broader health-only pattern to authorize a move: it has no requested slug.
- Keep the original error fields and the stream's classification separate. A fabricated HTTP status or `model_not_found` code would lose information on exhaustion.
- Keep the per-attempt eligibility gate. Once a replacement is selected for an SSE model rejection, cap the selection budget at this attempt and discard the earlier frame. A guard in the model handler alone would miss failed refresh and transient HTTP branches. Same-account refresh can still run. Closing a rejected iterator defers cancellation until cleanup completes. Locally assigned response IDs do not indicate acceptance.

## Risks / Trade-offs

- Replaying an accepted response could duplicate work → cover both ID locations, owner pins and visible output with a real local HTTP provider.
- Repeated rejections could consume unrelated account budgets → test a pool with a third eligible account and distinct replacement errors.
- Structured errors can resemble a model rejection → match only the exact sentence and allowed code forms, with negative cases for policy and unrelated validation errors.

## Migration Plan

No persistent migration. Run the synthetic HTTP regression and surrounding transport tests on the packaged candidate. Revert the stream decision changes to roll back.
