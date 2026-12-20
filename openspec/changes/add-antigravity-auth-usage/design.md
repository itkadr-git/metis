## Context

Antigravity authorizes through Google's OAuth 2.0 authorization-code flow with
PKCE, driven by the installed-application client identity published in
`router-for-me/CLIProxyAPI` (`internal/auth/antigravity/constants.go`), and
reads its account state through the Cloud Code control plane
(`https://daily-cloudcode-pa.googleapis.com`, `v1internal`). The published
sources pin the whole contract this module needs: the six-scope set, the
loopback `:51121/oauth-callback` redirect, the `loadCodeAssist`
full-eligibility-check body, the `onboardUser` LRO with GET polls, the
`fetchAvailableModels` and `retrieveUserQuotaSummary` probe bodies, the
google.rpc error envelope, and the terminal `TOS_VIOLATION*` reasons. CodexLB
already owns an authorization-code Google client (Gemini CLI pair), a
device-flow xAI client, a credential-safe Cursor client, the shared pooled
HTTP session and the resolved-upstream-route egress guard. The Antigravity
provider needs exactly this shape, but as its own isolated layer: the Gemini
module explicitly excludes the Antigravity pair, and the Cloud Code probes,
LRO lifecycle and TOS reasons have no counterpart in any existing client.

## Goals / Non-Goals

**Goals**

- One typed module that can generate a PKCE authorization URL, exchange the
  authorization code, refresh tokens, and read the daily Cloud Code account
  state: quota project and tiers, onboarded project, available models, and the
  quota summary.
- Distinct lifecycle error types for `invalid_grant` and Terms-of-Service
  violations so the later integration change can disable or reconnect an
  account without string matching.
- Reuse the repository's egress discipline: shared session or resolved route,
  direct egress only with an explicit opt-in; fixed credential-safe errors;
  bounded response reads; no tokens in logs.
- Deterministic unit coverage with fake HTTP only; no live accounts or secrets.

**Non-Goals**

- Request serving or inference, persistence (accounts, promo or quota state),
  the loopback callback server, browser launch, dashboard or API surface,
  routing or selection integration, schedulers, AICode downscoped-token
  exchanges (`/v1alpha:fetchQuotaStatus`, banked quota resets), deep per-model
  capability hints, new settings, live account handling.

## Decisions

### A separate client, not an extension of `google_oauth.py`

The Gemini module pins the Gemini CLI client pair and documents that the
Antigravity pair is deliberately excluded so the two providers cannot share
credentials silently. Antigravity also differs in surface: Cloud Code probes,
an LRO with poll validation, and lifecycle TOS reasons. A dedicated module
keeps both honest instead of growing provider switches.

### Constants are pinned from the published CLIProxyAPI sources

Client id/secret, callback port and path, scopes, endpoints, API version,
operation paths, the eligibility mode, the IDE type, the local workspace
placeholder IDs, the TOS reason set, the 96-byte PKCE verifier shape and the
default-tier fallback (`free-tier`) are pinned as public constants with the
source file named where they are defined. If upstream changes them, the fix is
one constants block. The upstream `User-Agent` is a dynamically resolved
Antigravity Hub version string, so this client deliberately sends no
Antigravity UA: impersonating a pinned version would be a worse contract than
relying on the standard endpoints.

### PKCE is mandatory on the authorization URL

The upstream builder attaches PKCE parameters only when a challenge is given;
this client always authorizes with PKCE, so `build_authorization_url` requires
a non-empty state and challenge and fails fast otherwise. The verifier is 96
random bytes base64url-encoded (128 characters) to match the upstream
`GeneratePKCECodes` shape.

### The onboardUser LRO is bounded and never re-POSTs on ambiguity

The upstream contract POSTs `/v1internal:onboardUser` exactly once, then polls
`GET /v1internal/<operation name>` until `done`. This module mirrors that with
three bounds: the poll URL is rebuilt from the operation name under strict
checks (length, no scheme/query/fragment/whitespace/control characters, no
traversal segments, same host as the onboarding base) so a hostile name cannot
redirect the poll; one shared monotonic deadline covers the POST and every
poll; and the poll-attempt cap and interval mirror the upstream defaults (30
attempts, 1s). A transport failure, a deadline hit or an exhausted attempt cap
never fires a duplicate POST, because onboarding may already be in flight
upstream. A done operation without a usable project ID is an invalid response,
not a reason to keep polling.

### Lifecycle errors are types, not codes

`invalid_grant` (authorization code or refresh token rejected) and the
`TOS_VIOLATION*` google.rpc ErrorInfo reasons both mean "stop retrying, change
the account lifecycle" -- but with opposite actions (reconnect vs. disable).
Both raise subclasses of `AntigravityClientError`, so callers can catch the
base for ordinary failures and the subclasses for lifecycle transitions.
Everything else stays a plain client error with an allowlisted OAuth code, the
RPC status identifier (a protocol enum, not free text), or `http_<status>`.

### Errors are fixed and credential-safe; responses are bounded

OAuth error codes are matched against an allowlist and every message is a
module constant; server `error_description`, in-band RPC `message` text,
transport exception text and URLs are never echoed -- they can embed token
fragments or proxy credentials. Transport logging records only the exception
class name and request id, and the raise is unchained so no traceback prints
the underlying text. Every response body is read through the same 1 MiB cap as
the Cursor client; an oversized body fails as an invalid response instead of
being read unbounded. Success logs never contain token values.

### Project IDs are normalized and placeholders dropped

`loadCodeAssist` and `onboardUser` responses carry the quota project under
several keys with optional `projects/` prefixes. The module mirrors the
upstream `NormalizeQuotaProjectID`/`IsLocalAntigravityProjectID` pair: one
case-insensitive prefix is stripped, local workspace placeholders
(`outside-of-project`, `default-cli-project`, `agy-sobi-project`) normalize to
nothing, and values with whitespace, control characters or path separators are
rejected, so a workspace placeholder can never become the quota project header
of a later integration.

## Risks / Trade-offs

- Endpoints and the client identity are pinned constants; if Google or
  CLIProxyAPI changes them, the fix is one constants block -- acceptable for a
  client that is exercised live only by the later integration change.
- Until a consumer exists the module can drift from persistence needs;
  mitigated by a small surface (three probe entry points plus the auth pair,
  pure helpers, frozen dataclasses) so reshaping at integration time is cheap.
- The quota summary parse covers `groups[].buckets[]` and the `summary`
  metric block but not every upstream variant (business `overageInfo`,
  AICode `availableCredits`); the typed result carries what the usage surface
  needs and stays open for extension at integration time.
