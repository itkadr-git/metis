## Context

Cursor exposes three public auth/usage surfaces the integration will need:
the API-key-to-token exchange used by first-party integrations (documented in
Cursor's published guides as `POST /auth/exchange_user_api_key` with a Bearer
API key), the Auth0 refresh grant the IDE uses (`POST /oauth/token` with the
public application client id, answering `access_token`, `id_token` and
`shouldLogout`), and the `DashboardService.GetCurrentPeriodUsage` Connect-RPC
JSON endpoint (Bearer access token plus `Connect-Protocol-Version: 1`,
amounts in cents, billing cycle bounds as unix-millisecond strings). The
facts are pinned from public documentation and published references; no live
Cursor account was used to derive them, and none was needed.

CodexLB already owns the pieces such a client must reuse: the shared pooled
HTTP session with its environment/SOCKS proxy policy, the resolved-upstream
route transport, and the route-or-direct-egress opt-in guard. The Cursor
provider needs exactly that shape of access as its own isolated layer --
identity families are separate, error text is provider-specific, and Cursor's
refresh contract (`shouldLogout`) differs from both OpenAI's rotating tokens
and xAI's omitted-token refresh.

## Goals / Non-Goals

**Goals**

- One typed module that exchanges an API key, refreshes IDE tokens with the
  logout signal, and returns a typed current-period usage snapshot.
- Reuse the repository's egress discipline: shared session or resolved route,
  direct egress only with an explicit opt-in.
- Fixed credential-safe errors, token-free logs, bounded response reads.
- Deterministic unit coverage with fake HTTP only.

**Non-Goals**

- Request serving or inference of any kind (no chat/completion transport, no
  descriptor change), persistence, routes, dashboard, refresh schedulers,
  routing or selection integration, new settings, live account handling.

## Decisions

### A separate client, not an extension of the OAuth/usage machinery

The OpenAI clients encode Codex endpoints, ChatGPT account headers and
rotating refresh semantics. Cursor differs on every one of those (API-key
exchange instead of authorization codes, a boolean logout signal, a
Connect-RPC dashboard service), so a dedicated module keeps both honest
instead of growing provider switches through `oauth.py`/`usage.py`.

### `shouldLogout` is a result, not an exception

Upstream signals "this refresh token is no longer valid" with HTTP 200 and
`shouldLogout: true`. Raising there would make callers unable to distinguish
revocation from transport failure, and retrying a revoked token would only
burn requests. `refresh_ide_token` therefore returns
`CursorTokenRefreshResult(should_logout=True)` and it is the caller's
contract to force reauthentication; a logged-in response without an access
token stays an invalid response.

### Usage parsing is tolerant at the edges, strict at the core

Observed payloads vary: free plans can omit `limit`, teams carry
`spendLimitUsage`, timestamps arrive as numeric strings. Every field is
optional except the `planUsage` block, whose absence or malformed shape is an
invalid response rather than a fabricated snapshot. Amounts stay integer
cents and cycle bounds stay unix milliseconds -- no currency or timezone
interpretation is invented at the client layer. Optional bounds outside the
JavaScript Date range are omitted so the backend response remains valid for
the dashboard consumer.

### Every response read is bounded

Token and usage payloads are small JSON documents. The reader caps each body
at a fixed byte limit and fails oversized responses as invalid. If EOF is
not yet visible at the limit, one additional byte is probed without adding
it to the body buffer. An empty read confirms that the complete body fits.

### Error messages are fixed; only allowlisted codes pass through

Transport failures (connection, proxy, TLS, read, timeout) map to one fixed
credential-free message on both paths -- aiohttp and proxy exception text can
embed the target URL and proxy credentials -- and the raise is unchained so
no traceback prints the underlying text. Logs record only the operation, the
request id, the status and the exception class name; token values never
appear in logs. Upstream 4xx/5xx bodies carry an error code and often a
message (Connect `code`/`message`, OAuth `error`/`error_description`), but
that text is upstream-controlled: a buggy or hostile endpoint could echo the
credential that was sent. The message therefore is always the fixed,
operation-specific fallback, and the code passes through only when it
matches the known Connect or OAuth protocol code sets; any other value
degrades to `http_<status>` while the HTTP status is preserved. An earlier
revision stripped and length-capped upstream message text instead;
integration review rejected that as a credential-echo channel, and
regression tests now feed credentials into every upstream error field and
assert their absence from exceptions and logs.

### No retries on credential-bearing POSTs

All three exchanges are POSTs carrying a credential. An ambiguous failure
(timeout after dispatch, route fallback) is reported, not replayed, matching
the OAuth client's position that replaying an ambiguous exchange is worse
than surfacing the failure. Retry policy belongs to the future integration
change that owns scheduling.

### Egress reuses the existing policy untouched

`require_route_or_direct_egress_opt_in` runs before any I/O; the direct path
leases the shared pooled session (so environment/SOCKS proxy policy applies)
and the routed path uses `CodexClient` over the resolved route, exactly like
the OAuth client. No new transport, no new settings.

## Risks / Trade-offs

- Endpoint paths and the public client id are pinned as constants; if Cursor
  changes them, the fix is one constants block -- acceptable for a client
  that is exercised live only by the later integration change.
- Until a consumer exists the module can drift from persistence needs;
  mitigated by a small surface (three async entry points, three frozen
  results, two pydantic blocks) so reshaping at integration time is cheap.
- Dropping upstream message text loses some diagnostic detail; the typed
  protocol code plus the preserved HTTP status keep failures distinguishable,
  the same trade the Grok OAuth client makes with its fixed message
  allowlist.
