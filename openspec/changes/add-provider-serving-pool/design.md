## Context

`add-provider-account-store` landed persistence for provider accounts, with
an explicit non-goal: routing and selection. The Grok routing integration and
the other roadmap providers need selection plus failure health before they
can wire in, but wiring is a later change. This increment lands the dormant
seam only.

## Goals / Non-Goals

**Goals**

- One selection entry point per provider: ACTIVE rows only, keyed by the
  (provider key, account key) pair the domain already defines.
- Fair, deterministic distribution provable under a substituted clock.
- Bounded per-account cooldowns for transient, rate-limit and quota
  failures, with success/release paths that never penalize.
- A reauth transition a stale 401/403 report cannot use to overwrite a
  fresher reimport or an operator pause.

**Non-Goals**

- Request routing, HTTP surfaces, dashboard surfaces, provider clients,
  refresh single-flight, cross-replica coordination, schema migration, new
  settings, and any edit to the ChatGPT LoadBalancer, `model_sources`, the
  grok adapter, autologin, backup or `main.py`.

## Decisions

### Replica-local memory, not database columns

Rotation and cooldown state live in the pool instance, keyed by identity.
Cooldowns are per-replica facts: one replica's rate-limit hit must not cool
an account everywhere, and keeping the tables in memory needs no migration
and no writes on the hot path. The cost -- losing health on restart -- is
acceptable for the first increment: lifecycle state stays durable in the
store, cooldowns re-warm on first failure.

### Least-recently-served with a selection ordinal

The selection key is the clock stamp of the record's last selection, then a
per-pool ordinal, then the account key. The ordinal keeps strict round-robin
fairness even when the injected clock stands still (fast tests, coarse
clocks), and the account-key fallback makes the very first pass deterministic
across replicas. `last_refresh` is never consulted: token freshness is not
usage, and using it would couple serving order to refresh scheduling.

### Winner-only decryption

`acquire` decrypts exactly the selected row. Decrypting every candidate to
"validate" them would copy every account's tokens into memory per request,
and a pool that silently skips undecryptable rows would hide keyrotation
breakage. An undecryptable winner therefore fails the acquire with an error
naming only provider and account key.

### Guards live on the lease

The lease carries the stored ciphertext bytes and last-refresh it was
acquired against, and `report_auth_rejected` uses exactly those values for
the conditional write. A lease that reports late -- after a reimport rotated
the credentials -- carries a stale guard, so the conditional write refuses it
instead of marking the fresh credentials broken. Keeping the guards on the
lease also makes the reporting call self-describing: no pool-side identity
table to go stale.

### Conditional UPDATE, not read-modify-write

`mark_reauth_required_if_unchanged` is a single conditional UPDATE guarded by
`state = 'active'`, the expected ciphertext, and (optionally) the expected
last-refresh. A read-modify-write through the ORM could not see a concurrent
reimport or operator pause between read and write on PostgreSQL. The guards
are the stored bytes and timestamp themselves: no plaintext enters the
method, nothing is re-encrypted, and the `False` answer is indistinguishable
between "row gone" and "row moved on" on purpose.

## Risks / Trade-offs

- Per-replica cooldowns mean each replica independently re-learns a failing
  account; acceptable until cross-replica health is designed with claims.
- A corrupt-ciphertext account blocks acquire for its provider with an error
  instead of being skipped; recovery is reimporting the account, which is
  the same operation an expired token needs.
- The conditional transition can still mark a "just-reimported-in-this-
  instant" record if the report races the reimport commit after the pool
  re-acquired; the guard ordering makes the window the width of one acquire,
  and the next reimport clears the state along the declared graph.
