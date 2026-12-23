## Context

The Copilot auth client is a two-stage flow by upstream design: the GitHub
device flow (RFC 8628 on `github.com`) mints the durable `ghu_` user token,
and that token is exchanged at `api.github.com/copilot_internal/v2/token`
for the short-lived Copilot session token. The client already isolates both
stages behind fixed credential-safe errors, bounded response bodies, and the
egress opt-in guard. The provider descriptor declares `refresh_required=False`
for exactly this grant shape.

## Goals / Non-Goals

- Goals: one operator surface that lands a Copilot account into the store
  safely, with every credential value confined to memory and ciphertext.
- Non-Goals: request serving, account selection, model sources, refresh
  scheduling, and any change to the Grok flow/store, Cursor, Antigravity, or
  the proxy.

## Decisions

- **Operator-supplied account key at start.** The device flow yields no
  verifiable upstream subject, and `GET /user` is deliberately out of scope,
  so there is nothing to derive an identity from. The start request carries
  the stable opaque account key; `identity_subject` stays `None` and the
  duplicate-subject machinery stays out of the flow. Reimporting the same
  key updates its one record through the existing idempotent onboarding
  service.
- **Proof-of-access gate.** The Copilot session exchange is the only cheap,
  credential-safe way to prove the durable token actually works before
  persisting it. The exchange runs once per successful poll, before any
  store write; a failed proof (including a transport failure during the
  exchange) turns the flow terminal `error` with the client's fixed message
  and leaves the store untouched.
- **Session token is proof-only.** The session token value is dropped when
  the completing call returns; it has no field on the flow record, the
  store, any response schema, any log line, or any audit detail. Only the
  expiry instant and the positive refresh hint survive as safe metadata,
  because an operator needs them to reason about the account's session
  lifetime without holding the secret itself. The `endpoints.api` base and
  any raw upstream payload never surface.
- **Separate bounded process-local store.** Mirrors the Grok flow store's
  shape (pending cap 8, store cap 32, terminal retention 16, lazy expiry,
  oldest-first pruning) but is a distinct instance: the flows, their caps,
  and their lifecycle evolve independently, and a restart loses pending
  flows (documented recovery: start a new one, unknown ids answer
  `copilot_flow_not_found`). The shared store lock covers state transitions
  only; provider calls and persistence run under the per-flow poll lock
  without blocking unrelated flows.
- **Egress through the shared pooled session.** Both client calls run with
  `allow_direct_egress=True` and no resolved route, matching the Grok device
  flow's opted-in pooled-session path.

### The add form runs the device flow in one pane

Copilot reuses the add-provider dialog instead of a separate toolbar entry:
selecting GitHub Copilot swaps the token block for the device-flow pane under
the shared account-key field, so the write gate, the error surface and the
clear-on-close discipline stay common, and the wrong-provider paths stay
regression-tested. The pane owns the RFC 8628 states: the explicit start, the
safe offer (verification URL as an external link, user code, countdown),
interval-driven polling that honors `slow_down`, retryable transport
pendings, safe terminals with restart, and a success view carrying only the
account result plus session expiry metadata. The hook copies the Grok device
hook's generation and timer discipline: close, provider switch, or unmount
bumps the generation, cancels timers, and drops late answers. Starting moves
focus into the pane because the clicked start button unmounts and the dialog
would otherwise dismiss itself on the resulting focus loss.

## Risks / Trade-offs

- A restart during a pending flow loses the in-memory device code; the
  operator starts a new flow. Accepted: flow state must not outlive the
  process, because it holds a live device-code secret.
- A GitHub grant that starts returning refresh tokens would be dropped by
  the fixed `refresh_token=None` import; the client model reserves the field
  for that future behavior, and this change pins the current profile.
- Concurrent polls of one flow are serialized per flow; concurrent flows are
  independent.

## Migration Plan

None: no database schema changes; the provider account table already stores
the profile (NULL refresh token, NULL identity subject).

## Open Questions

None.
