# Design

## Context

The ordinary source picker excludes Gemini. It replaces the full assignment set and changes the source filter on the key. Using it for a temporary one-model check would change routing for unrelated providers.

## Goals / Non-Goals

Let the named administrator test private discovery for an existing key against one prepared project mapping. Keep generation, spending, the public catalog, account credentials and ordinary key settings outside this operation.

## Decisions

- Use the existing pilot worker and HTTPS administrator checks. Require permission to inspect and assign keys. Preview the account, public model and key ID, then confirm the current server-issued reference in the same session. Use one bounded, expiring slot per key, with no silent replacement. Revocation clears pending and active access even if the project permit was withdrawn.
- Reuse the current account summary and exact model policy. Bind approval to the grant generation, project, key generation, administrator and public model. A scoped key must already allow the source. Never widen stored policy or synthesize an assignment for dispatch.
- Offer a private, bearer-only catalog using the pilot origin. Always consult current storage after authentication. Check the slot again after awaited work, fail closed on mismatches and suppress private identifiers. Losing the response does not trigger a retry.

## Risks / Trade-offs

- A worker restart loses all slots. Expiration and explicit revocation have the same effect. This is intentional for the single-worker pilot.
- A valid catalog entry proves only eligibility for discovery. A separately authorized generation step must enforce usage and transport policy independently.
