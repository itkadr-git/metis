## Context

GitHub Copilot access is two-stage by upstream design: the RFC 8628 device
flow on `github.com` (public VS Code Copilot Chat OAuth client id
`Iv1.b507a08c87ecfe98`, scope `read:user`) mints a durable GitHub user token
(`ghu_...`), and that durable token is exchanged at
`api.github.com/copilot_internal/v2/token` for the short-lived Copilot
session token that carries `expires_at`, a `refresh_in` hint and the Copilot
API base (`endpoints.api`). CodexLB already owns two device-flow clients (the
OpenAI Codex one and the xAI Grok one) plus the shared pooled HTTP session,
the resolved-upstream-route egress guard and the bounded response reader from
the Cursor client. The Copilot provider needs that same shape of access as
its own isolated layer: identity families are separate, GitHub reports OAuth
errors in the response body even alongside HTTP 200, and GitHub's durable
token carries no refresh token or server-side lifetime at all.

## Goals / Non-Goals

**Goals**

- One typed module that can start a device authorization, poll it to a
  durable token or a typed pending outcome, and exchange the durable token
  for a typed short-lived Copilot session.
- Reuse the repository's egress discipline: shared session or resolved route,
  direct egress only with an explicit opt-in, credential-safe fixed errors,
  bounded response reads.
- Deterministic unit coverage with fake HTTP only.

**Non-Goals**

- Persistence, routes, dashboard, polling loops/schedulers, routing or
  selection integration, Copilot model-request serving, new settings, live
  account handling.

## Decisions

### A separate client, not an extension of the OpenAI or xAI ones

The OpenAI client encodes Codex-specific PKCE device-auth ids and rotating
refresh tokens; xAI encodes a standard OAuth server with rotating refresh
behavior. GitHub differs on both: plain device flow without PKCE state, and a
durable `ghu_` token with no refresh grant at all. A dedicated module keeps
all three providers honest instead of growing provider switches through
existing clients.

### The device grant with the public VS Code Copilot Chat identity

Device flow is what the public VS Code Copilot Chat client uses, works
headless on a server, and needs no redirect URI. The module pins the public
facts: the two `github.com` endpoint paths, the published client id
`Iv1.b507a08c87ecfe98` and the `read:user` scope (no repository, code or
issue scopes are requested).

### Poll errors are read from the body regardless of the HTTP status

GitHub's token endpoint reports `authorization_pending`, `slow_down`,
`access_denied` and `expired_token` in the response body even when the
transport status is 200, so `poll_github_device_token` reads the `error` code
from the payload first and maps pending/slow-down to a typed
`CopilotDevicePending` outcome before considering the status.

### A durable token model with reserved refresh fields

The `ghu_` token is long-lived and carries no refresh token or expiry today,
so `GitHubTokens.refresh_token`/`expires_at` stay `None`; the fields are
reserved so a future GitHub refresh behavior (or a GHE shape that reports
`expires_in`) can populate them without reshaping the model or the storage
that consumes it. `expires_at` is computed only from an actually reported
`expires_in`, in naive UTC with an injectable `now`, matching the xAI client
and the repository's naive-UTC convention.

### The session exchange is a GET with pinned editor headers

The public VS Code Copilot Chat client performs
`GET /copilot_internal/v2/token` with a `Bearer` durable token and editor
identity headers (`Editor-Version`, `Editor-Plugin-Version`,
`Copilot-Integration-Id`, a `GitHubCopilot*` user agent); integrations
without them are rejected. The module pins those public header values as
constants and requires `token`, a positive epoch `expires_at` and
`endpoints.api` in the response; `refresh_in` is optional because older
response shapes omit it.

### Bounded responses like the Cursor client

Auth payloads are small JSON documents, so every response body is read
through the same `COPILOT_MAX_RESPONSE_BYTES` cap as the Cursor client; an
oversized body fails as `invalid_response` instead of consuming unbounded
memory. Buffered route-transport responses and streaming aiohttp responses
take the same cap.

### Errors are fixed and credential-safe

OAuth error codes are matched against an allowlist; every message is a module
constant. GitHub API error bodies carry free-text `message` fields and OAuth
bodies carry free-text `error_description`; transport exception text and URLs
can embed tokens or proxy credentials. None of that is echoed: unknown codes
reduce to a status-derived code with the generic fixed message, transport
failures map to the fixed `transport_error` message on both the direct and
routed paths, logging records only the exception class name and request id,
and the raise is unchained so no traceback prints the underlying text.

### No claims helper

Unlike the xAI JWT, the GitHub `ghu_` token is opaque, so there is nothing to
decode locally; account identity arrives with the later integration change.

## Risks / Trade-offs

- The session-token endpoint is a GitHub-internal surface that public clients
  rely on without a stability guarantee; if GitHub changes or revokes it, the
  fix is one constants block plus the integration layer -- acceptable for a
  client that is exercised live only by the later integration change.
- The pinned editor header values can age; they are public constants so the
  integration change can refresh them without touching the flow logic.
- Until a consumer exists the module can drift from persistence needs;
  mitigated by a small surface (three async entry points, one helper, four
  frozen dataclasses) so reshaping at integration time is cheap.
