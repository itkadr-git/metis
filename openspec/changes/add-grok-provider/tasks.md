## 1. Client module

- [x] 1.1 Add `app/core/clients/xai_oauth.py` with the xAI device-flow
  constants (endpoints, public Grok CLI client id, scope set) and the frozen
  result models (`XaiDeviceCode`, `XaiTokens`, `XaiDevicePending`,
  `XaiAccountClaims`).
- [x] 1.2 Implement `request_xai_device_code`, `poll_xai_device_token` and
  `refresh_xai_tokens` over the shared session or a resolved route, with the
  direct-egress opt-in guard and fixed credential-safe error mapping.
- [x] 1.3 Implement refresh-token preservation, naive-UTC expiry computation
  with injectable `now`, the `slow_down` interval helper, and the unverified
  claims extraction helper.

## 2. Tests

- [x] 2.1 Cover the device-code request contract: form body (client id,
  scope), URL, RFC-default interval/expiry, missing-field rejection, and
  base/scope overrides.
- [x] 2.2 Cover poll semantics: `authorization_pending`/`slow_down` pending
  outcomes, `access_denied`/`expired_token` stops with fixed messages, unknown
  error codes, missing-token rejection, and no echo of server
  `error_description`.
- [x] 2.3 Cover refresh: rotated token returned, omitted token preserved,
  `invalid_grant` fixed message, empty-token rejection, and expiry math with
  injected `now`.
- [x] 2.4 Cover the egress guard, transport-failure mapping (direct and
  routed) with secret-free messages and logs, and the claims helper
  (typed payload, string exp, malformed totals, no token echo).

## 3. Verification

- [x] 3.1 Run Ruff check/format, `ty check`, the new unit suite, and strict
  OpenSpec validation for the change and the specs tree.

## 4. Serving client

- [x] 4.1 Add `app/core/clients/grok.py` with the chat-proxy serving
  constants (endpoint, pinned Grok CLI identity headers, bounds) and the
  typed `GrokStreamEvent` relay over the shared session or a resolved route,
  behind the same egress opt-in guard.
- [x] 4.2 Strip the four unsupported Responses fields from a copy of the
  payload at the provider boundary, and relay upstream SSE events and usage
  with CR/LF/CRLF and split-chunk framing.
- [x] 4.3 Bound streaming (idle gap, per-event bytes, stream bytes,
  pre-stream error bodies) and classify pre-stream failures distinctly:
  401/403 credentials, 402 payment, 426 version, 429 free-usage versus
  generic rate limit, `http_<status>`, and non-SSE 200 as `invalid_response`.
- [x] 4.4 Fail truncated streams as `stream_truncated` and mid-stream
  transport losses as the fixed `transport_error` without inventing terminal
  events, releasing responses and constructed clients on success, failure
  and early abandonment.

## 5. Tests and verification

- [x] 5.1 Cover the serving contract in `tests/unit/test_grok.py` with
  deterministic fake HTTP/SSE: identity headers, payload strip, event/usage
  relay, framing splits, bounds, every status mapping, mid-stream EOF and
  read drops, and ownership/release on success, failure and early break.
- [x] 5.2 Run Ruff check/format, `ty check`, the unit suite, and strict
  OpenSpec validation for the change and the specs tree.
## 6. Dashboard device onboarding

- [x] 6.1 Add `app/modules/account_providers/grok_auth.py`: the bounded
  in-memory flow store (pending cap, store cap, terminal retention, lazy
  expiry), the `GrokDeviceOnboardingService` (start plus one bounded
  provider poll per poll/status call), and the
  `/api/provider-accounts/grok/auth/{start,poll,status}` routes behind the
  dashboard session, preset admin, and dashboard admin+write gates.
- [x] 6.2 Persist successful polls once through
  `ProviderAccountOnboardingService` with the provider subject as the
  stable account key and identity subject, carrying access, refresh, and
  id tokens (additive `id_token` on `XaiTokens`) and claims metadata;
  respond with the stored account's identity and lifecycle view only.
- [x] 6.3 Map poll outcomes safely: pending/slow_down with widened
  intervals, retryable transport failures, terminal
  `expired`/`denied`/`error` with fixed credential-safe messages,
  idempotent terminal re-polls, unknown-flow and capacity envelopes, and
  exactly-once success audit without secrets.
- [x] 6.4 Register the router in `app/main.py` behind
  `require_preset_admin`; add the Grok device schemas to the
  provider-account schemas module.

## 7. Tests

- [x] 7.1 Route-level coverage in
  `tests/integration/test_grok_device_onboarding_api.py` over the real
  FastAPI routes with faked xAI client functions: start offer without the
  device code, pending/slow_down widening, success onboarding with
  encrypted ciphertext, audit-once idempotency, transport retryability,
  expired/denied/unknown terminals, duplicate-subject refusal, shape
  failures, store bounds and pruning, restart loss, access gates, and
  validation envelopes.

## 8. Verification

- [x] 8.1 Run the focused suites (grok onboarding, xAI client, provider
  account unit + API), Ruff check/format, `ty check` at the changed-file
  scope, and strict OpenSpec validation for the change and the specs tree.

## 9. Device-auth dashboard

- [x] 9.1 Add a Grok device option beside manual onboarding with verification and polling UI.
- [x] 9.2 Honor slow_down, terminal retry, close/unmount cleanup and late-response invalidation.
- [x] 9.3 Add five locales and focused component tests; typecheck and tests pass.
