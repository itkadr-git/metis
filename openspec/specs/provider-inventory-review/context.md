# Preparing an account inventory

[Offline review](spec.md) helps an operator compare two snapshots without putting proposed mappings in the serving store. Supply the published shared-bridge registry, never a private profile directory, and the [provider list](../account-providers/spec.md#requirement-a-rendered-provider-account-record-carries-identity-metadata-lifecycle-and-timestamps-only) filtered to Gemini from the same organization. Bridge addresses are checked for consistency with the profile number and never contacted. Standard input can carry one document.

For example, profile 17 can have the same normalized email as a paused Gemini account. Review reports 17 under `review_paused` and preserves the operator's pause. Two profiles sharing that email both require manual investigation. A record missing an email can hide a possible counterpart, so a missing match alone cannot justify creating another account.

Labels and dashboard metadata are hints. The owner must confirm the Google identity separately. The [release boundary](../subscription-release-scope/spec.md) and [Gemini API project requirements](../model-source-routing/spec.md#requirement-gemini-api-calls-require-explicit-project-authority) govern subsequent use. The operator instructions are in the [database guide](../../../docs/database.md#review-google-ai-profiles).
