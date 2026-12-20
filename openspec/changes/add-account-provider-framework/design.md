## Context

Metis currently proxies one upstream family: ChatGPT/Codex accounts, tracked by
`AccountStatus` and the account selection machinery in `app/modules/accounts`
and `app/modules/proxy`. The roadmap adds Grok, Cursor, Gemini, Antigravity and
GitHub Copilot as separate providers. None of them has an integration point
yet, so this change lands only the shared vocabulary those integrations will
consume, and deliberately stops there.

## Goals / Non-Goals

**Goals**

- One typed place that answers: which providers exist, what can their accounts
  do, where do credentials come from, and what durable states can an account
  or its program activations be in.
- Structural isolation: per-provider account state, with the Google split
  (Antigravity ban leaves Gemini usable) guaranteed by construction and locked
  by tests.
- A safe, secret-free error surface and an immutable registry.

**Non-Goals**

- API/dashboard/database wiring, persistence, provider clients, live upstream
  calls, routing or selection changes, new settings.

## Decisions

### Pure domain layer first

There is no natural consumer yet: account rows, the selection loop and the
dashboard all still speak ChatGPT/Codex. Building the framework as a
dependency-free domain module keeps the first provider integration honest --
it will wire the framework into persistence and routing in its own change
instead of this change inventing a schema or an endpoint nobody uses.

### Providers are declared in code, not stored

Adding a provider is a release-time decision reviewed in OpenSpec, so
descriptors are module-level constants and the registry exposes lookups only.
That removes the registration API, the global mutable table, and the whole
class of "which providers are loaded" drift.

### The Google split is structural, not a rule

`ProviderIdentityFamily` describes where credentials come from; it is never
part of a state key. Account state is scoped to (provider key, opaque account
key) on frozen snapshots whose transitions return new objects, so two
providers behind one Google account hold two independent states by
construction. Tests pin the ban-isolation case rather than re-deriving it.

### Activation is a separate axis per declared program

Program activations (first one: the Antigravity promo) live on the snapshot as
a per-program map with their own transition graph, and providers declare the
programs they support. Using an undeclared program is an error, so Gemini
structurally cannot carry an Antigravity promo state, and pausing or banning an
account never touches its activation records (revocation is an explicit
`REVOKED` move).

### Minimal durable lifecycle, runtime health stays where it is

Rate limits and quota windows are runtime selection signals owned by the
existing account machinery; the lifecycle graph here tracks durable
provider-side facts only (active, paused, reauth-required, banned, retired).
This keeps the framework from duplicating `AccountStatus`, which remains the
ChatGPT/Codex runtime model until that provider's integration change unifies
them.

### Errors carry identifiers only

Framework messages are built from provider keys, program keys and state names;
descriptor and snapshot fields are denylist-tested against token/secret/
password/credential names, and the account key is documented as an opaque
identifier. Nothing in the framework can accept or echo a credential.

## Risks / Trade-offs

- Capability sets for roadmap providers are intentionally narrow
  (`request_serving` only, plus Google OAuth refresh where known); each
  provider's integration change widens its own descriptor, so the framework
  never claims behaviour nobody implemented.
- Enum-only provider keys mean a new provider is a code change; accepted,
  because providers ship with product releases and never via configuration.
- Until a consumer exists, the framework can drift from integration needs;
  mitigated by keeping the surface small (six files, no store, no persistence)
  so reshaping it at first integration is cheap.
