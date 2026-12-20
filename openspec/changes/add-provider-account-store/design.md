## Context

`account-providers` is a pure domain layer: descriptors, lifecycle and
activation state machines, an immutable registry -- deliberately without
persistence. The provider integrations on the roadmap now need the durable
counterpart: where an account's tokens live between refreshes and where its
durable lifecycle state is stored. The existing `accounts` table is the
ChatGPT/Codex runtime model (rate limits, quota windows, routing policy) and
is keyed by install-local account ids; bolting generic providers onto it
would couple the roadmap providers to ChatGPT-specific columns.

## Goals / Non-Goals

**Goals**

- One store keyed exactly like the domain: (provider key, opaque account key).
- Credentials only as `TokenEncryptor` ciphertext, at a single write path.
- Repository-owned domain mapping: snapshots in, safe errors out.
- Provable upgrade/downgrade on a throwaway database.

**Non-Goals**

- Routing or account-selection reads, provider clients, upstream calls,
  API/dashboard surfaces, activation-program persistence (the activation
  axis stays in the domain until a program needs durable records), new
  settings.

## Decisions

### The identity pair is the primary key

`provider_accounts` uses composite primary key (`provider_key`,
`account_key`) instead of a surrogate id. The pair is the domain's
`ProviderAccountSnapshot.identity`; uniqueness of the pair -- the storage
contract the OpenSpec delta demands -- is the primary key itself, upsert
targets it directly, and explicit deletion addresses exactly one row. Two
providers behind one Google account hold two independent rows by
construction, the same structural Google split the domain pins.

### The repository owns the domain mapping, not the column type

`state` is stored as a plain `String(32)` carrying the declared enum value,
not as a PostgreSQL-native enum. The domain enum stays the single source of
truth: writes come from `ProviderAccountSnapshot` (already validated), and
every read maps the stored value back through `ProviderAccountState`, failing
closed with an `AccountProviderError` that names only the provider key and
the stored value. This avoids a PostgreSQL enum type lifecycle in migrations
(and repeats of the 2026-03-10 enum value-casing incident) and keeps a hotfixed
database row from crashing a read with an uncontrolled `ValueError`.

### One encryptor call per token, at the write path

`upsert` encrypts access/refresh/id arguments before any ORM object is
touched; rows never carry plaintext, and decrypted values exist only inside
the frozen `ProviderAccountCredentials` value object returned by
`decrypt_credentials`. There is no read-your-plaintext list/get variant: the
only decryption surface is explicit. `id_token` is nullable because generic
providers may not issue one; access and refresh are required.

### Store-only: no routing reads

Nothing in selection or routing imports the repository. The store is inert
until a provider integration change wires it in -- the same sequencing the
framework change used for the domain layer.

## Risks / Trade-offs

- Downgrade drops the table with its stored rows; stored accounts are
  re-importable by their provider integration, and keeping a dropped store
  across a downgrade would strand ciphertext the older binary cannot name.
- `list` maps every row's state eagerly, so one corrupt row fails a listing;
  that is the intended fail-closed behavior over silently returning an
  unmappable record.
- No optimistic locking / `updated_at` compare-and-swap: there is exactly one
  writer path per identity today (the repository), and concurrency-heavy
  refresh flows arrive with the provider integrations that need them.

## Migration Plan

Single revision `20261220_050000_add_provider_accounts` above
`20261219_000000_scale_api_key_credit_counters`. Upgrade creates the table
guarded by an inspector check (pre-merge builds that already created it
upgrade cleanly); downgrade drops it. Proven on a throwaway SQLite database
by `tests/integration/test_provider_accounts_migration.py`: parent -> revision
-> insert -> downgrade -> upgrade to head, single-head asserted from the
script directory.
