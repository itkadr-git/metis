## Context

The provider account store persists one encrypted row per (provider key,
opaque account key) with a declared lifecycle value, and the domain pins
the lifecycle transition graph. The graph already refuses undefined moves,
but an import service still has to decide, per stored state, what a fresh
import means -- and every provider integration landing now (Gemini OAuth,
Antigravity auth, Copilot device flow) needs the same decision made once.

## Goals / Non-Goals

**Goals**

- One idempotent write seam over `ProviderAccountRepository`, keyed exactly
  like the domain identity pair.
- Lifecycle outcomes that are deliberate per stored state, enforced by the
  declared graph -- no second state machine in the service.
- Duplicate-identity behavior defined per provider, with a safe error.
- Plaintext credentials confined to in-memory call arguments with
  repr-safe payload fields; nothing logged, nothing rendered.

**Non-Goals**

- HTTP/dashboard/CLI surfaces and DI context providers (later integration
  change), provider clients and upstream calls, routing/selection reads,
  activation-program persistence, new settings, schema changes.

## Decisions

### The declared graph stays the only lifecycle enforcer

`_resolve_onboarded_state` maps each stored state to an import outcome and
routes every actual move through `transition_account_state`:

| stored state | import outcome |
| --- | --- |
| (no record) | create as `active` |
| `active` | keep `active`, credentials replaced |
| `paused` | keep `paused`, credentials replaced |
| `reauth_required` | declared move to `active` -- fresh working credentials are exactly what the state demands |
| `banned` / `retired` | no declared move toward serving; `transition_account_state` raises before any write, row untouched |

The service never mutates state values directly, so a future graph change
re-decides onboarding behavior automatically.

### A pause is an operator decision, not a token problem

`paused` is kept on reimport even though the graph declares
`paused -> active`. Auto-resuming a paused account because tokens rotated
would turn a credential import into an operational resume; resuming stays
an explicit lifecycle move for a later control-plane change.

### Identity-subject uniqueness guards forked identities, per provider

The store's identity is the (provider, account key) pair; `identity_subject`
is descriptive metadata that identifies the same upstream principal. Two
account keys claiming one subject on one provider would silently fork one
principal into two lifecycle states, so the service refuses the second
claim with `DuplicateProviderAccountIdentityError` naming only the provider
key and both account keys. Reimporting a subject under its own account key
is the normal idempotent path, imports without a subject never conflict,
and the same subject under another provider stays two independent records
(the Google split). The check scans the provider's rows at import time;
concurrent writers could interleave past it, bounded by the store's
single-writer semantics -- the primary-key uniqueness of the identity pair
itself is never at risk.

### Plaintext confinement is structural, not procedural

Token fields on `ProviderAccountImport` use `field(repr=False)`, so
accidental `repr`/log of a payload cannot leak values. The result dataclass
carries only the domain snapshot, `created`, and the previous lifecycle
state; errors inherit the framework's safe-message discipline (provider
keys, account keys, state names, credential roles only). The module makes
no logging calls. Persistence stays ciphertext-only because credentials
reach the store exclusively as `ProviderAccountRepository.upsert` arguments.

### Idempotency is reported, not hidden

The result reports `created` and `previous_state` so callers (audit, future
UI) can distinguish an insert from an in-place update without reading
credentials. Reimporting identical values replaces the row with equal
content -- observable only in `last_refresh`, which honestly records the
moment the store last accepted these credentials.

## Risks / Trade-offs

- The duplicate-subject scan reads all rows of one provider per import;
  acceptable at roadmap scale, revisitable with a lookup when a provider
  integration needs it.
- `[primary-key]` identity uniqueness is database-enforced; the subject
  guard is application-level (see decision above).

## Migration Plan

None -- the `provider_accounts` table and the repository already exist; the
service is additive.

## Open Questions

- Which surface (dashboard route, CLI) exposes onboarding first, and with
  what authorization -- deferred to the integrating provider change.
