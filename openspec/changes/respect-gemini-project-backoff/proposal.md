## Why

Internal Gemini dispatch currently releases the lease neutrally for every result. After a rate limit another attempt can immediately reach the same project and model, even through a different account. A provider outage also leaves the affected account eligible immediately. The current failure code for embedded 5xx does not distinguish an outage from ordinary rejected content.

## What Changes

- Respect project and native-model limits across Gemini grants on the same worker. Keep the existing per-account transient backoff for provider 5xx.
- Recognize structured quota failures, distinguish provider failures from local errors, and defer failed lease health until the key reservation has been handled.
- Preserve the original owner for signed continuations, operator pauses and the single-attempt contract. Verify expiry and recovery using an injected clock.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `account-providers`: replica-local project and model admission during Gemini backoff.
- `model-source-routing`: internal Gemini rejection classification and settlement order.

## Impact

Serving pool, Gemini generation and model lookup, project dispatch, tests. No public registration, new credentials, storage migration or automatic cross-project routing.
