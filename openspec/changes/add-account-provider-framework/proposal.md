## Why

The Metis roadmap adds non-OpenAI upstreams -- Grok, Cursor, Gemini, Antigravity,
GitHub Copilot -- as account pools. Today every account is implicitly a
ChatGPT/Codex account: one status enum, one lifecycle, no typed place that says
which providers exist, what their accounts can do, or how their states relate.
Two roadmap constraints shape the vocabulary before any provider integration:
providers must stay separate (a Cursor rollout or Grok outage must not bleed
into OpenAI account selection), and Google identity must be split per provider
-- an Antigravity ban on a Google account must leave Gemini on that same
account usable. Landing the minimal typed domain layer now gives every future
provider integration one shared language instead of per-provider ad-hoc enums.

## What Changes

- **New pure-domain module** `app/modules/account_providers` -- no routes, no
  database, no dashboard surface, no upstream calls.
- **Typed provider descriptors**: the existing OpenAI Codex pool plus the five
  roadmap providers, each a separate provider key with display name, identity
  family, capability set, and declared activation programs. Declarations are
  code, not configuration; roadmap entries are typed placeholders whose
  capability sets narrow to what is known today.
- **Independent state machines**: account lifecycle
  (active/paused/reauth_required/banned/retired) per (provider, account), and
  per-program activation state (not_activated/pending/activated/failed/revoked)
  -- including the Antigravity promo -- that never reads or writes the
  lifecycle axis. Undefined moves are rejected; transitions return new
  snapshots instead of mutating.
- **Immutable registry**: built once from the declared descriptors, lookup by
  enum or string key, identity-family queries, no registration or mutation API,
  no global mutable registry.
- **Safe errors**: an `AccountProviderError` family carrying only provider
  keys, program keys and state names. Descriptors and account snapshots carry
  no secrets; the account identity is an opaque provider-side identifier.

Not in this change: API/dashboard/database wiring, persistence, provider client
implementations, live upstream calls -- each arrives with its provider's own
integration change, which will also refine that provider's capability set.

## Capabilities

### New Capabilities

- `account-providers`: the typed provider descriptors, capability and
  activation-program declarations, the account lifecycle and activation state
  machines, the immutable registry, the isolation rules (per-provider state,
  Google split), and the safe error surface.

### Modified Capabilities

- (none)

## Impact

- Code: `app/modules/account_providers/{__init__,descriptors,states,accounts,registry,errors}.py`
  (all new), `tests/unit/test_account_providers.py` (new).
- OpenSpec: `openspec/changes/add-account-provider-framework/` (new).
- No edits to existing files, no `CODEX_LB_*` settings, no schema migration,
  no dashboard-visible surface.
