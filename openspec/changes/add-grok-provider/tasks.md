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
