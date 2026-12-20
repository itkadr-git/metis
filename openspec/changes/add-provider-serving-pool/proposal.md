## Why

The provider account store keeps credentials and durable lifecycle state, but
nothing selects accounts for serving: `ProviderAccountRepository` is
store-only, and the roadmap providers (Grok first, then Cursor, Gemini,
Antigravity, GitHub Copilot) each need a serving pool before their routing
integration can land. The existing ChatGPT `LoadBalancer` stays untouched;
this change adds the narrow seam those integrations will call.

## What Changes

- **New serving module** `app/modules/account_providers/serving.py`:
  `ProviderServingPool` selects one ACTIVE account per (provider key, opaque
  account key) for a caller that already decided to serve that provider.
- **Replica-local first increment**: rotation and cooldown tables live in the
  pool instance's memory only. No database writes, no schema migration, no
  cross-replica claims, no refresh single-flight.
- **Deterministic fair distribution**: least-recently-served under an
  injected `Clock` (plus a per-selection ordinal), unserved accounts in
  account-key order. `last_refresh` is never read as a usage signal.
- **Bounded per-account cooldowns** for transient, rate-limit and quota
  failures: weighted base delay, backoff per consecutive failure, capped at a
  maximum; expiry restores eligibility under the injected clock.
- **No-penalty paths**: reporting success clears failure health, and
  releasing a lease -- like a disconnect or an idle end of use -- records
  nothing.
- **Conditional reauth transition**: new repository method moves a record
  ACTIVE -> REAUTH_REQUIRED only when the row still carries the credential
  ciphertext (and last-refresh) the lease was acquired against, so a fresher
  reimport or an operator pause wins; no plaintext and no re-encryption.
- **Credentials stay sealed**: only the selected record's credentials are
  decrypted, they exist only inside the returned lease, and the lease, its
  repr and every pool error render identity only.

Not in this change: HTTP routing or LoadBalancer wiring, provider clients,
refresh single-flight, public API or dashboard surfaces, schema migration,
new `CODEX_LB_*` settings, and changes to `model_sources`, the grok adapter,
autologin, backup or `main.py`. The pool is dormant until a provider
integration change activates it.

## Capabilities

### New Capabilities

- (none -- the `account-providers` capability is extended)

### Modified Capabilities

- `account-providers`: adds the serving-pool requirements (active-only
  replica-local selection, deterministic fair distribution, bounded
  cooldowns, no-penalty success/release paths, winner-only credential
  decryption, conditional reauth transition) and restates the routing
  exclusion so the unactivated pool is covered by it.

## Impact

- Code: `app/modules/account_providers/serving.py` (new),
  `app/modules/account_providers/repository.py` (one conditional method).
- Tests: `tests/unit/test_account_provider_serving.py` (new), run on an
  isolated file-backed SQLite database.
- OpenSpec: `openspec/changes/add-provider-serving-pool/` (new) and the
  canonical `openspec/specs/account-providers/spec.md` synced in the same
  revision.
- No migration, no settings, no dashboard-visible surface, no routing
  behavior change.
