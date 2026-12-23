## 1. Client module

- [x] 1.1 Add `app/core/clients/google_oauth.py` with the Gemini CLI public
  installed-app constants (authorization/token/userinfo endpoints, client id
  and client secret, scope set, manual and loopback redirects) and the frozen
  result models (`GoogleTokens`, `GoogleUserIdentity`).
- [x] 1.2 Implement the pure authorization builders: PKCE S256 pair, hex
  state, loopback redirect URI, and the PKCE authorization URL with
  `access_type=offline` for the manual and loopback redirect flavors.
- [x] 1.3 Implement `exchange_google_authorization_code`,
  `refresh_google_tokens` and `fetch_google_user_identity` over the shared
  session or a resolved route, with the direct-egress opt-in guard and fixed
  credential-safe error mapping.
- [x] 1.4 Implement refresh-token preservation, naive-UTC expiry computation
  with injectable `now`, and status-first reduction of Google's varied error
  bodies.

## 2. Tests

- [x] 2.1 Cover URL/state generation: full query contract (response type,
  client id, manual redirect, scope set, offline access, S256 challenge,
  state), loopback redirect override, out-of-range ports, PKCE pair
  consistency, and state shape/uniqueness.
- [x] 2.2 Cover the authorization-code exchange: form body (grant, code,
  verifier, client id/secret, redirect URI), fast-fail on missing code or
  verifier, token parsing with injected-clock expiry, missing access token,
  and unknown-error reduction to status codes.
- [x] 2.3 Cover refresh: rotated token returned, omitted token preserved,
  `invalid_grant` fixed message without echoing `error_description`, empty
  refresh token rejection, and missing/zero `expires_in` yielding no expiry.
- [x] 2.4 Cover userinfo identity (Bearer GET, typed subject/email/name,
  `invalid_token` fixed message, missing-identity rejection, no token echo),
  the egress guard, transport-failure mapping (direct and routed) with
  secret-free messages and logs, and the routed paths with owned-client
  cleanup.

## 3. Verification

- [x] 3.1 Run Ruff check/format, `ty check`, the new unit suite, and strict
  OpenSpec validation for the change and the specs tree.
