# Preparing an account inventory

[Offline review](spec.md) helps an operator compare two snapshots without putting proposed mappings in the serving store. Supply the published shared-bridge registry, never a private profile directory, and the [provider list](../account-providers/spec.md#requirement-a-rendered-provider-account-record-carries-identity-metadata-lifecycle-and-timestamps-only) filtered to Gemini from the same organization. Bridge addresses are checked for consistency with the profile number and never contacted. Standard input can carry one document.

For example, profile 17 can have the same normalized email as a paused Gemini account. Review reports 17 under `review_paused` and preserves the operator's pause. Two profiles sharing that email both require manual investigation. A record missing an email can hide a possible counterpart, so a missing match alone cannot justify creating another account.

Labels and dashboard metadata are hints. The owner must confirm the Google identity separately. The [Gemini API project requirements](../model-source-routing/spec.md#requirement-gemini-api-calls-require-explicit-project-authority) apply to API dispatch. They are separate from web profile transfer.

## Local Gemini Web inventory

[One-time transfer](spec.md#requirement-gemini-web-profile-transfer-is-an-explicit-atomic-operation) accepts the public metadata snapshot. The preview fingerprint covers the organization and sorted number/address assignments. A later run can append profiles or repeat the same assignments. If profile 17 reappears with a different address, the entire batch fails: manually reconcile the source before previewing it again. A smaller input never retires missing profiles.

[Local reads](spec.md#requirement-imported-gemini-web-profiles-are-independently-readable) use only the Metis database. The importer drops the old service addresses. No browser data is involved. The table is separate from routable grants and the [release boundary](../subscription-release-scope/spec.md) still governs sign-in and serving. See the [operator instructions](../../../docs/database.md#transfer-gemini-web-profiles).

The [Gemini view](spec.md#requirement-accounts-shows-the-local-gemini-web-inventory-separately) keeps the web count next to the web records. For example, `API 0` and 52 web profiles can coexist after a transfer. Adding them together would present unverified profiles as provider accounts. A failed read shows a dash until a successful reload. The shared search field filters the local list by exact profile number or part of an address.
