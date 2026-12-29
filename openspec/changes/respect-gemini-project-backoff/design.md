## Context

The internal Gemini adapter selects an approved grant for a project. Generation and lookup use that grant exclusively but end in unconditional release. Google documents rate limits per project with model-dependent limits (https://ai.google.dev/gemini-api/docs/rate-limits?hl=en). Changing accounts is not a recovery path for that quota.

## Goals / Non-Goals

Respect pressure on the selected project and native model across its accounts, isolate transient server errors, and preserve explicit ownership, operator decisions and single-attempt behavior. No public activation, credential mutations, retry loop or implicit selection of a different billing project.

## Decisions

- Retain the serving pool's injected clock and weighted, capped delays. For Gemini model leases, rate and quota reports use a shared project/model gate, not the account timer. Apply it on selection and before generation after lookup. Already-dispatched successful turns may finish, but cannot clear a concurrent pause. Non-model leases and other providers keep their existing behavior.
- Classify real HTTP and in-band 429 and 5xx on the model lookup and generation path. Treat a structured quota reason or a QuotaFailure with violations as quota evidence. Accept a bounded numeric Retry-After on HTTP pressure. Keep local validation, client limits, denied access, idle disconnects and unclassified malformed data neutral. Never store or echo diagnostics from the provider.
- Transfer a classified failure to the existing deferred-health callback while the account is still claimed. Check current grant and claim after key release; failed release or supersession releases neutrally. A local admission refusal reports remaining wait, makes no inference attempt and does not increase the delay. The low-level transport without a dispatch owner stays suitable for protocol tests.

## Risks / Trade-offs

Backoff is worker-local. A pause is a bounded delay, not a prediction of the provider's quota reset. An independent approved project must be selected by the caller. Revert the change to restore prior admission without a data migration.
