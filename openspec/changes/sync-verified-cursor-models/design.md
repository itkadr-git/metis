# Design

## Context

See [proposal](proposal.md). The personal key is available only during onboarding. The Agent transport accepts one base ID; the SDK inventory can also include parameterized variants. The existing grant-scoped sync and capability tables already support selection by upstream model.

## Goals / Non-Goals

- Bind verified owner, inventory, managed mappings and access in one transaction on both login paths. Provide a usable first setup with explicit client assignment.
- Exclude background login, storing the personal credential, guessing transport variants, testing paid inference automatically or changing other provider policies.

## Decisions

- Fetch the official inventory once before taking the existing import lock. The direct HTTP client uses the SDK's personal-key GET contract rather than spawning another helper or exchanging twice. Accept safe base IDs only; discard descriptive and variant metadata. Fail with `cursor_catalog_unavailable` instead of replacing a usable grant with an unknown inventory.
- Use the existing owner lock, grant generation, capability and binding rows. Defer the account commit for the dedicated path until the same transaction includes replacement observations and source provisioning. Roll back on failure. Return a setup computed from the same transaction rather than a post-commit read of a possibly different grant.
- Create and bind `src_cursor_subscription` only on a fresh install without manual sources. Add missing mappings by exact ID without replacing operator overrides or bypassing disabled aliases. Preserve a null binding after deletion. Manual sources remain operator-managed, selectable and subject to the same observation gate. Show a review state for ambiguous setup.
- Include `account.sourceSetup` with `status`, `sourceId`, `models` and `lastSuccessAt` in the protected list and both onboarding results. `configured` means enabled mappings for that owner's grant. Other states are `account_inactive`, `reauth_required`, `source_disabled`, `not_synced` and `review_required`. Expose the opaque log reference only to account writers in the list. Use the same provider-specific label in request details and on the account row, guarded by conversation read and account write permissions. Reuse the existing model-aware serving lease and pre-dispatch revalidation for HTTP. Keep the operator configuration picker distinct from client eligibility.

## Risks / Trade-offs

- A catalog outage delays new enrollment → preserve the prior working grant; retry via an explicit connection.
- Advertised IDs can still fail at inference or incur charges → show discovery distinctly, verify actual streams, usage and billing in the owner-approved live acceptance.
- Manual sources can conflict → do not auto-adopt or rewrite them; require operator review when ambiguous.

## Migration Plan

Existing tables suffice. Reconnect legacy Cursor accounts to observe their inventory before enabling requests. Validate with isolated fixtures and deploy only with the approved candidate. To roll back, disable affected client assignments before reverting the application because older versions do not check observations.
