## Why

The Metis 1.29 roadmap adds Gemini as a separate upstream account pool. The
account-provider framework already declares `gemini` in the Google identity
family, but nothing in the codebase can obtain or renew Google OAuth
credentials for it: the first integration point is the OAuth client that turns
a Gemini CLI authorization into tokens a future account row can store and
refresh. Landing it as an isolated client module keeps the provider boundary
clean -- no OpenAI assumptions leak into Google auth, and no Google specifics
leak into the existing account machinery -- while the later layers
(persistence, callback serving, routing, selection) are designed against a
stable typed surface.

## What Changes

- **New isolated client** `app/core/clients/google_oauth.py`: the PKCE S256
  authorization-code flow against Google's OAuth endpoints
  (`accounts.google.com/o/oauth2/v2/auth`,
  `oauth2.googleapis.com/token`) using the public installed-app client id and
  client secret published by `google-gemini/gemini-cli`
  (`packages/core/src/code_assist/oauth2.ts`) and the Gemini CLI scope set
  (`cloud-platform`, `userinfo.email`, `userinfo.profile`). The Antigravity
  client identity is a different pair and is deliberately out of scope.
- **Authorization URL and state generation**: a manual-flow URL over the
  `codeassist.google.com/authcode` redirect (the user copies the displayed
  code) and a loopback redirect builder
  (`http://127.0.0.1:<port>/oauth2callback`), both with `access_type=offline`,
  a PKCE S256 challenge and a 32-byte hex state. No callback server, no
  browser launch, no persistence.
- **Typed flow results**: a token result (access token, optional refresh
  token, computed naive-UTC expiry, granted scope) and a userinfo identity
  result (subject, email, name -- never a token).
- **Refresh with preservation**: `refresh_google_tokens` keeps the previous
  refresh token when the response omits one, because Google may return only a
  new access token on refresh.
- **Existing egress idioms**: exchanges go through the shared aiohttp session
  or a resolved upstream route, with direct egress behind the same
  `allow_direct_egress` opt-in guard as every other client; transport and
  OAuth failures map to fixed credential-safe messages that never echo server
  text, URLs or tokens.
- **Deterministic tests** under `tests/unit/test_google_oauth.py` using fake
  HTTP responses -- no network, no database, no live accounts or secrets.

Not in this change: account persistence, the loopback callback server, the
dashboard/API surface, routing, selection, schedulers, Antigravity support,
live credentials -- each arrives with the Gemini integration change that
consumes this client.

## Capabilities

### New Capabilities

- `gemini-auth`: the Google OAuth surface for Gemini accounts --
  authorization URL/state/PKCE generation (manual and loopback redirects),
  authorization-code exchange, refresh preservation, expiry computation,
  userinfo identity, the egress opt-in requirement, and credential-safe
  errors.

### Modified Capabilities

- (none)

## Impact

- Code: `app/core/clients/google_oauth.py` (new),
  `tests/unit/test_google_oauth.py` (new).
- OpenSpec: `openspec/changes/add-gemini-provider/` (new).
- No edits to existing files, no `CODEX_LB_*` settings, no schema migration,
  no dashboard-visible surface, no routing or persistence changes.
