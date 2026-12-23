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
- A serving-side module that spends those credentials: relay Responses
  requests over the Grok CLI chat proxy as HTTP SSE, with bounded streaming
  and honest failure semantics.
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

### Serving relays upstream events; it does not transform them

`stream_grok_response` yields every JSON SSE event in arrival order with its
`event:` type and parsed payload; usage stays on the terminal
`response.completed` payload, exposed by `grok_usage_from_event` for both the
`response.usage` and top-level shapes. Comment-only and non-object data
blocks are skipped rather than fabricated into events.

### The CLI chat proxy is the serving endpoint, with pinned CLI identity

Subscription free-usage lives on `cli-chat-proxy.grok.com/v1`, which verifies
the official Grok CLI by its identity headers and answers 426 when the
reported version is below its floor. The endpoint, `X-XAI-Token-Auth`,
`x-grok-client-identifier`, `x-grok-client-version` and `User-Agent` are
pinned as public constants; if xAI raises the floor, the fix is one
constants block, same trade as the OAuth endpoints.

### Unsupported Responses fields are stripped at the provider boundary only

CodexLB speaks the full OpenAI Responses request shape; the chat proxy
rejects a few OpenAI-only fields. `previous_response_id`, `stream_options`,
`safety_identifier` and `prompt_cache_retention` are popped from a copy of
the payload in this module and nowhere else, so routing and callers keep the
full shape.

### Status failures are classified distinctly

401 and 403 are separate credential errors, 402 is payment required, 426 is a
client-version signal, and the two 429 shapes are distinguished: bodies
carrying free-usage-exhausted markers (`subscription:free-usage-exhausted`,
`free usage`, `tokens (actual/limit)`) map to `free_usage_exhausted`, other
429s to `rate_limited`. Every message is a fixed repository constant; bodies
are read only up to a fixed byte bound and never echoed, because a buggy or
hostile endpoint could reflect credentials.

### Truncation is honest: no invented terminal events

A stream that ends before a terminal event (`response.completed`,
`response.failed`, `response.incomplete`, `error`) fails as
`stream_truncated`; a mid-stream transport loss maps to the fixed
`transport_error` message. The serving layer downstream must be able to
distinguish "upstream stopped talking" from a completed response, so the
client never appends a synthetic terminal event, and a trailing partial
block is not relayed.

### Streaming is bounded at the client

Idle gaps raise the shared `StreamIdleTimeoutError`, oversized events and
over-cap streams raise the shared `StreamEventTooLargeError`, and defaults
(`GROK_STREAM_IDLE_TIMEOUT_SECONDS`, `GROK_MAX_EVENT_BYTES`,
`GROK_MAX_STREAM_BYTES`) are caller-overridable. The byte framing reuses the
relay's CR/LF/CRLF blank-line scanning semantics, so chunk splits and CRLF
framing parse identically.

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

## Dashboard device-onboarding increment

### The dashboard drives the poll loop; the server runs one bounded exchange per call

The OpenAI device flow runs a server-side poll task per flow. That shape
needs durable slot ownership because the flow spans replicas. The Grok
operator surface is simpler: `poll` and `status` each run ONE token-endpoint
exchange (bounded by the client's fixed 30-second timeout) and return the
RFC 8628 verdict, so the dashboard decides when to poll again.
`authorization_pending` and `slow_down` are typed outcomes, and `slow_down`
widens the reported interval through the client's `next_poll_interval` — no
server-side sleep loop, no background task to own or clean up.

### Flow state is process-local memory, bounded, and allowed to be lost

Device codes are short-lived single-use secrets with no value after the
offer lapses, so persisting them buys little and costs a migration plus
cross-replica coordination this increment deliberately excludes. Flows live
in one in-memory store, separate from the OpenAI OAuth singleton, bounded
three ways: pending flows past their deadline turn `expired` lazily on the
next look, terminal flows are retained only up to a small cap pruned
oldest-first, and starts beyond the pending cap are refused with a fixed
envelope. A restart loses pending flows; the unknown-id answer is a safe
404 and the operator starts again — restart-loss is the documented
recovery, not a defect.

### The account key is the provider subject; duplicates ride the existing refusal

The JWT subject of the returned access token is the only stable,
provider-side identity available at onboarding time, so it is both the
opaque account key and the `identity_subject`. That makes a repeat
authorization for the same xAI account idempotent through the existing
reimport path, while a subject already onboarded manually under a different
account key hits the existing duplicate-identity refusal — terminal `error`
on the flow, nothing written, message naming only provider and account
keys. A token response without a subject or refresh token fails the flow
before any write.

### Transport failures are retryable pending, not terminal

The device code survives egress hiccups, so a fixed transport failure keeps
the flow `pending` and the operator retries the same flow; every other
allowlisted provider failure turns the flow terminal (`expired`, `denied`,
or generic `error`) with the client's fixed credential-safe message.
Unexpected internal failures collapse to one fixed message logged with the
exception class name only, so response text, provider bodies, and tracebacks
never carry credential material or device codes.

### The id token is captured additively on the client

The xAI token response may include an OIDC `id_token`; the client's payload
model previously ignored it. `XaiTokens` gains an optional `id_token` and
the onboarding request carries it through the existing encrypted column, so
all three credentials land in the store without reshaping the client's
other contracts.

### Egress is the shared pooled session behind the explicit opt-in

No upstream route is resolved (routing is out of scope), so the service
passes `allow_direct_egress=True`, the client's existing opt-in that sends
the exchange over the shared pooled aiohttp session. The guard still
fails fast if both route and opt-in are absent, and the tests assert the
opt-in is the only egress path used.

### Success is audited exactly once, via claimed facts

The flow store records the success facts and hands them to the route layer
exactly once (`claim_success_audit_facts`), so repeated success polls
re-report the outcome without a second audit row. The event mirrors the
existing provider-account audit shape: dashboard actor, `provider_account`
target, identity/lifecycle details — never the user code, verification URL,
device code, or tokens.
