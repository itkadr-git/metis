## Context

Google exposes the standard OAuth 2.0 authorization-code flow with PKCE on
`accounts.google.com` / `oauth2.googleapis.com`. The Gemini CLI
(`google-gemini/gemini-cli`, `packages/core/src/code_assist/oauth2.ts`) drives
it with a public installed-app client id and client secret -- Google documents
that an installed application's embedded client secret is not treated as a
secret -- and identifies the signed-in account through the
`www.googleapis.com/oauth2/v2/userinfo` endpoint. CodexLB already owns one
authorization-code OAuth client (the OpenAI Codex one), an RFC 8628 device-flow
client (xAI), plus the shared pooled HTTP session and the resolved-upstream-route
egress guard. The Gemini provider needs exactly the Google shape of access, but
as its own isolated layer: identity families are separate, error text is
provider-specific, and Google's refresh and error-body behavior differ from both
existing clients.

## Goals / Non-Goals

**Goals**

- One typed module that can generate a manual or loopback authorization URL
  with PKCE S256 and state, exchange the authorization code for tokens,
  refresh tokens, and read the account identity from userinfo.
- Reuse the repository's egress discipline: shared session or resolved route,
  direct egress only with an explicit opt-in, credential-safe fixed errors.
- Deterministic unit coverage with fake HTTP only; no live accounts or secrets.

**Non-Goals**

- Persistence, the loopback callback server, browser launch, dashboard or API
  surface, routing or selection integration, schedulers, Antigravity support,
  new settings, live account handling.

## Decisions

### A separate client, not an extension of the OpenAI or xAI ones

The OpenAI client encodes Codex-specific endpoints, device-auth ids and
rotating refresh tokens; the xAI client encodes the device grant. Google
differs on every one of those (authorization-code + PKCE, manual and loopback
redirects, refresh tokens that may be absent from refresh responses, nested
error bodies), so a dedicated module keeps all three honest instead of growing
provider switches through `oauth.py` or `xai_oauth.py`.

### Authorization-code + PKCE, mirroring the Gemini CLI

Device flow is not what the Gemini CLI uses: it authorizes through a browser,
either by binding a loopback port or by showing the user a code at
`codeassist.google.com/authcode`. The module mirrors those public facts --
endpoints, installed-app client id/secret, the three-scope set, the manual
redirect, the loopback redirect shape (`127.0.0.1:<port>/oauth2callback`),
`access_type=offline`, S256 challenges and 32-byte hex states. PKCE is applied
to both redirect flavors.

### URL and redirect generation without serving

`build_authorization_url` and `loopback_redirect_uri` are pure string builders;
binding the port and accepting the callback belongs to the later integration
change (serving). This keeps the isolated layer free of sockets while still
letting persistence code display a URL and pre-compute the state/verifier it
must verify at callback time.

### Refresh preserves the prior refresh token

Google may omit `refresh_token` in a refresh response while the previous one
stays valid (rotation is not guaranteed per response). Dropping it would strand
the account after the first refresh, so `refresh_google_tokens` carries the
input token over into the result whenever the response omits one.

### Expiry is computed once, from `expires_in`, naive UTC

The repository stores naive-UTC timestamps, so `GoogleTokens.expires_at` is
`now + expires_in` in naive UTC, and `None` when the server omits or zeroes
`expires_in`. `now` is an explicit parameter on the exchange and refresh paths
so persistence code and tests stay deterministic instead of patching clocks.

### Errors are fixed and credential-safe

OAuth error codes are matched against an allowlist; every message is a module
constant. Server `error_description` text, transport exception text and URLs
are never echoed -- they can embed token fragments or proxy credentials -- and
transport logging records only the exception class name and request id. The
raise is unchained so no traceback prints the underlying text either. Identity
helpers return claim strings only; the access token never appears in a result,
a log line or an exception.

### Status-first error reduction for Google's varied error bodies

Google error bodies vary by surface: the token endpoint returns flat OAuth
codes (`{"error": "invalid_grant"}`), other surfaces return nested objects
(`{"error": {"code": 500, ...}}`), and fronting proxies can return HTML. The
token path therefore checks the HTTP status before payload validation and
reduces unparseable or non-OAuth bodies to a status-derived code
(`http_<status>`) with a fixed message, so a 500 is never misreported as an
`invalid_response`.

### Identity comes from userinfo, not from decoding `id_token`

The Gemini CLI caches the account email from
`https://www.googleapis.com/oauth2/v2/userinfo`; the module mirrors that and
returns typed identity strings (subject, email, name) without JWT decoding or
signature verification. A rejected token surfaces as `invalid_token` with a
fixed message; a response without any identity is `invalid_response`.

### Public installed-app constants, Antigravity excluded

The client id/secret pair and scopes are pinned as public constants copied from
the Gemini CLI source, with the installed-app rationale recorded where they are
defined. Antigravity uses a different Google client pair and is a separate
provider descriptor in `account-providers`; its constants stay out of this
module on purpose so the two providers cannot share credentials silently.

## Risks / Trade-offs

- Endpoints, the client id/secret pair and scopes are pinned as public
  constants; if Google or the Gemini CLI changes them, the fix is one
  constants block -- acceptable for a client that is exercised live only by the
  later integration change.
- Until a consumer exists the module can drift from persistence needs;
  mitigated by a small surface (three async entry points, four pure helpers,
  two frozen dataclasses) so reshaping at integration time is cheap.
- The loopback flow needs a callback server at integration time; the pure
  builders here already fix the URI shape and state/verifier contract, so the
  server only has to verify them.
