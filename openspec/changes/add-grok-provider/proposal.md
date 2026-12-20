## Why

The Metis roadmap adds Grok as a separate upstream account pool. The
account-provider framework already declares `grok` with the `xai` identity
family, but nothing in the codebase can obtain or renew xAI credentials: the
first integration point is the OAuth client that turns a Grok CLI device
authorization into tokens a future account row can store and refresh. Landing
it as an isolated client module keeps the provider boundary clean -- no
OpenAI assumptions leak into xAI auth, and no xAI specifics leak into the
existing account machinery -- while the later layers (persistence, routing,
selection) are designed against a stable typed surface.

## What Changes

- **New isolated client** `app/core/clients/xai_oauth.py`: the RFC 8628 device
  flow against xAI's public OAuth endpoints (`auth.x.ai/oauth2/device/code`
  and `auth.x.ai/oauth2/token`) using the public Grok CLI client id and the
  Grok CLI scope set (`openid profile email offline_access grok-cli:access
  api:access`).
- **Typed flow results**: a device-code offer (`device_code`, user code,
  verification URL, poll interval, expiry), a token result (access token,
  optional refresh token, computed naive-UTC expiry, granted scope), and a
  typed pending outcome separating `authorization_pending` from a
  `slow_down` backoff.
- **Refresh with preservation**: `refresh_xai_tokens` keeps the previous
  refresh token when the response omits one, because xAI may return only a
  new access token on refresh.
- **Claims helper**: `extract_xai_account_claims` decodes the unverified JWT
  payload (subject, email, name, expiry) without logging or returning the
  token.
- **Existing egress idioms**: exchanges go through the shared aiohttp session
  or a resolved upstream route, with direct egress behind the same
  `allow_direct_egress` opt-in guard as every other client; transport and
  OAuth failures map to fixed credential-safe messages that never echo server
  text, URLs or tokens.
- **Deterministic tests** under `tests/unit/test_xai_oauth.py` using fake
  HTTP responses -- no network, no database.

Not in this change: account persistence, dashboard/API surface, routing,
selection, polling loops or schedulers, live credentials -- each arrives with
the Grok integration change that consumes this client.

## Capabilities

### New Capabilities

- `grok-auth`: the xAI device-flow OAuth surface -- device authorization and
  token exchange contracts, poll outcome semantics (pending, slow down,
  denied, expired), refresh preservation, expiry computation, the egress
  opt-in requirement, credential-safe errors, and claims extraction.

### Modified Capabilities

- (none)

## Impact

- Code: `app/core/clients/xai_oauth.py` (new),
  `tests/unit/test_xai_oauth.py` (new).
- OpenSpec: `openspec/changes/add-grok-provider/` (new).
- No edits to existing files, no `CODEX_LB_*` settings, no schema migration,
  no dashboard-visible surface, no routing or persistence changes.
