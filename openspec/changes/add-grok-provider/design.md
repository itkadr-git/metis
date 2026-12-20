## Context

xAI exposes the standard RFC 8628 OAuth 2.0 device flow on `auth.x.ai` with
public Grok CLI client credentials, the same shape the Grok CLI itself uses.
CodexLB already owns one device-flow OAuth client (the OpenAI Codex one) plus
the shared pooled HTTP session and the resolved-upstream-route egress guard.
The Grok provider needs exactly that shape of access, but as its own isolated
layer: identity families are separate, error text is provider-specific, and
xAI's refresh behavior differs from OpenAI's rotating single-use tokens.

## Goals / Non-Goals

**Goals**

- One typed module that can start a device authorization, poll it to tokens
  or a typed pending outcome, refresh tokens, and extract identity claims.
- Reuse the repository's egress discipline: shared session or resolved route,
  direct egress only with an explicit opt-in, credential-safe fixed errors.
- Deterministic unit coverage with fake HTTP only.

**Non-Goals**

- Persistence, routes, dashboard, polling loops/schedulers, routing or
  selection integration, new settings, live account handling.

## Decisions

### A separate client, not an extension of the OpenAI one

The OpenAI client encodes Codex-specific endpoints, PKCE device-auth ids and
rotating refresh tokens. xAI differs on every one of those (standard device
grant, no `device_auth_id`, refresh tokens that may be absent from refresh
responses), so a dedicated module keeps both honest instead of growing a
provider switch through `oauth.py`.

### The device grant, not the browser authorization-code flow

Device flow is what the public Grok CLI uses, works headless on a server, and
needs no redirect URI or PKCE state on our side. The module mirrors the
public facts: the two endpoint paths, the client id and the scope set.

### Typed pending outcome instead of `None`

The Codex client's token exchange signals "still pending" by returning
`None`, which loses the RFC 8628 `slow_down` instruction. `poll_xai_device_token`
returns a frozen `XaiDevicePending(slow_down=...)` so a caller can widen its
interval via `next_poll_interval` without parsing error strings.

### Refresh preserves the prior refresh token

xAI may omit `refresh_token` in a refresh response while the previous one
stays valid. Dropping it would strand the account after the first refresh, so
`refresh_xai_tokens` carries the input token over into the result whenever
the response omits one.

### Expiry is computed once, from `expires_in`, naive UTC

The repository stores naive-UTC timestamps, so `XaiTokens.expires_at` is
`now + expires_in` in naive UTC. `now` is an explicit parameter on the poll
and refresh paths so persistence code and tests stay deterministic instead of
patching clocks.

### Errors are fixed and credential-safe

OAuth error codes are matched against an allowlist; every message is a module
constant. Server `error_description`, transport exception text and URLs are
never echoed -- they can embed token fragments or proxy credentials -- and
transport logging records only the exception class name and request id. The
raise is unchained so no traceback prints the underlying text either.

### Claims are decoded, never verified or logged

`extract_xai_account_claims` base64url-decodes the JWT payload without
signature verification (that is an auth-server job) and returns identity
strings plus expiry. Malformed input yields empty claims; the token itself
never appears in the result, a log line or an exception.

## Risks / Trade-offs

- Endpoint paths, client id and scopes are pinned as public constants; if xAI
  changes them, the fix is one constants block -- acceptable for a client that
  is exercised live only by the later integration change.
- Until a consumer exists the module can drift from persistence needs;
  mitigated by a small surface (three async entry points, two helpers, four
  frozen dataclasses) so reshaping at integration time is cheap.
- Pending detection relies on RFC 8628 `error` codes; a server that reported
  pending bodies with HTTP 200 would still map correctly because the code is
  read from the payload regardless of status.
