# Design

## Context

The exchange response supplies only an access token. The [Cursor user endpoint](https://cursor.com/docs/cloud-agent/api/endpoints) supplies `userId` for a personal key; service/team keys lack it. The [SDK](https://cursor.com/docs/sdk/typescript) bills runs with personal credentials to their owner's plan. A usage snapshot is not a request or proof that a particular model is usable.

## Goals / Non-Goals

Identify the owner independently of key rotation, support retries while preserving pause and make the personal-key method findable in Russian. Do not start a batch login, send inference traffic, grant client keys or silently adopt any legacy row. The same verified onboarding service can later receive the result of a provider-approved browser login.

## Decisions

- Verify identity on the fixed public API origin before exchange and usage proof. Use a typed positive user ID, not email, name, key hash, unverified token contents or a client claim. Retain only validated display email; ignore key name and raw user metadata.
- Serialize Cursor owner resolution with the write, after network I/O. Use existing store columns, a reserved subject `cursor:user:<id>` and, by default, a deterministic key `cursor-user-<id>`. A previous caller may still send an explicit non-reserved alias for a new identity. Resolve a verified alias on subsequent implicit imports. Guard both dedicated and generic imports against binding collisions. Keep existing lifecycle, audit and ciphertext handling in one place.
- Reuse the same dashboard form from the provider section and the automatic sign-in console. Label manual key import explicitly, separate it from the batch provider contract and never report a model as ready on the strength of usage proof.

## Risks / Trade-offs

- A pre-existing Cursor label may not carry any verifiable user ID → refuse ambiguous automatic enrollment or overwrite; keep the old grant usable for explicit operator reconciliation. Store no personal API keys to perform this check later.
- The user endpoint can refuse a key or be unavailable → expose fixed safe errors without fallback or mutation. Re-import a personal key with user-info access after resolution.
- An additional network round-trip delays import → use the existing bounded client, keep DB locks outside all provider calls.

## Migration Plan

No schema change. Ship as a package after isolated checks. Verify existing identities using read-only metadata. Earlier clients can supply their prior alias; do not use an older client to relabel an account. Rollback uses the previous approved image and preserved store after operator consent.
