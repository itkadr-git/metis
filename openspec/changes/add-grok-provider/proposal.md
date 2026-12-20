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
- **New isolated serving client** `app/core/clients/grok.py`: the Grok CLI
  chat-proxy relay (`POST https://cli-chat-proxy.grok.com/v1/responses`) that
  spends the OAuth credentials. It sends the pinned public Grok CLI identity
  headers, strips the four Responses fields the chat proxy does not accept
  from a copy of the payload, relays the upstream SSE events and usage as
  delivered, and bounds consumption (idle gap, per-event bytes, stream bytes).
- **Distinct failure taxonomy**: 401/403 credential errors, 402 payment, 426
  client-version signal, 429 free-usage-exhausted markers versus generic 429,
  unknown statuses as `http_<status>`, non-SSE 200 as `invalid_response` --
  all with fixed credential-safe messages; a stream that ends before a
  terminal event fails as `stream_truncated` and never invents one.
- **Deterministic fake-HTTP/fake-SSE tests** under `tests/unit/test_grok.py`,
  including mid-stream drops, with no network, no database and no live
  accounts.
- **Dashboard device-onboarding increment**: `app/modules/account_providers/
  grok_auth.py` wires the client and the existing
  `ProviderAccountOnboardingService` into an operator dashboard API --
  `POST /api/provider-accounts/grok/auth/start` (verification URL, user code,
  interval, lifetime, opaque flow id) and poll/status routes that run one
  bounded provider poll per call. Success persists the access, refresh, and
  id tokens once through the existing encrypted onboarding path, keyed by the
  stable provider subject, and answers only account identity and lifecycle.
  Flow state is bounded in-memory process-local state, separate from the
  OpenAI OAuth flow state, and a restart loses pending flows by design.
- The token result now carries the OIDC `id_token` when the server issues
  one, so all three credentials land in the encrypted store (additive,
  optional field).

Not in this change: routing, selection, model-source wiring, request serving,
lifecycle pause/resume, token-refresh scheduling, a dashboard frontend, or
flow persistence across restarts -- each arrives with the Grok integration
change that consumes this surface. Serving Grok accounts stays with
`add-grok-subscription-source` and later integration changes.

## Capabilities

### New Capabilities

- `grok-auth`: the xAI device-flow OAuth surface -- device authorization and
  token exchange contracts, poll outcome semantics (pending, slow down,
  denied, expired), refresh preservation, expiry computation, the egress
  opt-in requirement, credential-safe errors, and claims extraction -- plus
  the dashboard device-onboarding increment that persists tokens through the
  encrypted provider account onboarding behind preset-admin routes.
- `grok-serving`: the Grok CLI chat-proxy serving surface -- the pinned CLI
  identity headers, the provider-boundary request-field strip, event and
  usage relay semantics, bounded streaming, the distinct status taxonomy, and
  truncation without invented terminal events.

### Modified Capabilities

- (none)

## Impact

- Code: `app/core/clients/xai_oauth.py` (new),
  `app/core/clients/grok.py` (new), `tests/unit/test_xai_oauth.py` (new),
  `tests/unit/test_grok.py` (new),
  `app/modules/account_providers/grok_auth.py` (new),
  `tests/integration/test_grok_device_onboarding_api.py` (new); additive
  `id_token` on the xAI token result; schemas added to the provider-account
  schemas module; router registration in `app/main.py`.
- OpenSpec: `openspec/changes/add-grok-provider/` (new) and the canonical
  `openspec/specs/grok-auth/` capability.
- No `CODEX_LB_*` settings, no schema migration, no routing or selection
  changes, no refresh scheduler.
