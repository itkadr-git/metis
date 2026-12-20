## Why

The Metis roadmap adds GitHub Copilot as a separate upstream account pool. The
account-provider framework already declares `github_copilot`, but nothing in
the codebase can obtain or renew Copilot credentials: the first integration
point is the auth client that turns a GitHub device authorization into a
durable `ghu_` token and exchanges that durable token for the short-lived
Copilot session token a future account row can store and refresh. Landing it
as an isolated client module keeps the provider boundary clean -- no OpenAI
assumptions leak into GitHub auth, and no GitHub specifics leak into the
existing account machinery -- while the later layers (persistence, routing,
selection) are designed against a stable typed surface.

## What Changes

- **New isolated client** `app/core/clients/copilot_oauth.py`: the RFC 8628
  device flow against GitHub's public OAuth endpoints
  (`github.com/login/device/code` and
  `github.com/login/oauth/access_token`) using the public VS Code Copilot
  Chat client id (`Iv1.b507a08c87ecfe98`) and the `read:user` scope, plus the
  Copilot session-token exchange (`api.github.com/copilot_internal/v2/token`)
  with the editor headers the public VS Code Copilot Chat client sends.
- **Typed flow results**: a device-code offer (`device_code`, user code,
  verification URL, poll interval, expiry), a durable token result (`ghu_`
  token, token type, granted scope, with optional `refresh_token` and
  `expires_at` fields reserved for a future GitHub refresh behavior), a typed
  pending outcome separating `authorization_pending` from a `slow_down`
  backoff, and a short-lived Copilot session result (session token, naive-UTC
  `expires_at`, optional `refresh_in`, `endpoints.api`).
- **Existing egress and safety idioms**: exchanges go through the shared
  aiohttp session or a resolved upstream route, with direct egress behind the
  same `allow_direct_egress` opt-in guard as every other client; response
  bodies are bounded by a fixed size cap; transport and OAuth failures map to
  fixed credential-safe messages that never echo server text, URLs or tokens.
- **Deterministic tests** under `tests/unit/test_copilot_oauth.py` using fake
  HTTP responses -- no network, no database.

Not in this change: account persistence, dashboard/API surface, routing,
selection, polling loops or schedulers, serving Copilot model requests, live
credentials -- each arrives with the Copilot integration change that consumes
this client.

## Capabilities

### New Capabilities

- `copilot-auth`: the GitHub Copilot auth surface -- device authorization and
  token exchange contracts, poll outcome semantics (pending, slow down,
  denied, expired), the durable `ghu_` token model with reserved refresh
  fields, the Copilot session exchange contract, the egress opt-in
  requirement, bounded responses, and credential-safe errors.

### Modified Capabilities

- (none)

## Impact

- Code: `app/core/clients/copilot_oauth.py` (new),
  `tests/unit/test_copilot_oauth.py` (new).
- OpenSpec: `openspec/changes/add-copilot-provider/` (new).
- No edits to existing files, no `CODEX_LB_*` settings, no schema migration,
  no dashboard-visible surface, no routing, persistence or serving changes.
