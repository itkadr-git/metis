## 1. Client module

- [x] 1.1 Add `app/core/clients/antigravity.py` with the pinned public
  constants from the published CLIProxyAPI antigravity sources (installed-app
  client id/secret, callback port 51121 and `/oauth-callback` path, the
  six-scope set, Google authorization/token endpoints, the daily Cloud Code
  base and `v1internal` operation paths, `FULL_ELIGIBILITY_CHECK`,
  `ANTIGRAVITY`, the local workspace placeholder IDs and the `free-tier`
  fallback) and the frozen result models (`AntigravityTokens`,
  `AntigravityLoadCodeAssistResult`, `AntigravityAvailableModels`,
  `AntigravityQuotaSummary` with bucket and metric blocks).
- [x] 1.2 Implement the pure helpers: the 96-byte PKCE verifier/challenge
  pair, hex state, callback redirect URI with port validation, quota project
  normalization with local-placeholder rejection, and the PKCE authorization
  URL (`access_type=offline`, `prompt=consent`, S256) requiring a state and
  challenge.
- [x] 1.3 Implement `exchange_authorization_code` and `refresh_tokens` over
  the shared session or a resolved route with the direct-egress opt-in guard,
  refresh-token preservation, naive-UTC expiry from an injectable clock, and
  the fixed credential-safe error mapping with the
  `AntigravityInvalidGrantError` lifecycle type.
- [x] 1.4 Implement the daily Cloud Code probes (`load_code_assist`,
  `onboard_user`, `fetch_available_models`, `fetch_quota_summary`) with the
  documented bodies, the strictly validated LRO poll URL, bounded polls under
  one shared deadline with no duplicate POST, project/tier/catalog/quota
  parsing, and the `AntigravityTOSViolationError` lifecycle type for
  `TOS_VIOLATION*` reasons in in-band or HTTP Google RPC error envelopes.
- [x] 1.5 Implement the shared bounded body reader (1 MiB cap for aiohttp
  streaming, buffered route and duck-typed responses) and transport-failure
  mapping to the fixed credential-free message on both the direct and routed
  paths.

## 2. Tests

- [x] 2.1 Cover the constants and pure helpers: published client identity and
  cloudcode facts, full authorization-URL query contract (response type,
  client id, callback redirect, scope set, offline access, consent prompt,
  S256 challenge and method, state), redirect/scope/client overrides,
  fast-fail on empty state or challenge, callback port validation, PKCE pair
  consistency, state shape/uniqueness, and project normalization with
  placeholder rejection.
- [x] 2.2 Cover the token pair: authorization-code form body with the default
  and explicit redirect, fast-fail on missing code/verifier, token parsing
  with injected-clock naive-UTC expiry, missing-access-token rejection,
  refresh-grant body with rotation and preservation, missing/zero `expires_in`
  yielding no expiry, and empty refresh token rejection.
- [x] 2.3 Cover the lifecycle and error mapping: `invalid_grant` raising
  `AntigravityInvalidGrantError` with the fixed message and no
  `error_description` echo, allowlisted codes passing through with fixed
  messages, unknown codes and HTML/non-JSON bodies reducing to
  status-derived codes, in-band RPC errors on 200 responses, and TOS reasons
  (in-band and on HTTP failures) raising `AntigravityTOSViolationError`.
- [x] 2.4 Cover `loadCodeAssist` (documented body with and without a
  normalized project, placeholder dropped, tier/project parsing, default-tier
  fallback), `onboardUser` (POST body, immediate completion, LRO polling with
  the exact poll URL, version-prefix stripping, invalid operation names,
  done-without-project rejection, deadline stop without a duplicate POST,
  attempt cap, tier/token fast-fails), `fetchAvailableModels` (catalog and
  web-search IDs, project inclusion and placeholder omission, malformed
  payload and null-payload rejection, empty catalog) and
  `retrieveUserQuotaSummary` (bucket and metric parsing across camelCase and
  snake_case, project/token fast-fails, empty quota data rejection).
- [x] 2.5 Cover the cross-cutting guarantees: the egress guard failing fast
  for all six entry points, direct and routed transport failures mapping to
  the fixed message with secret-free logs, success logs never containing
  token values, oversized bodies failing as invalid responses on both paths,
  and the routed path reusing a supplied transport client with owned-client
  cleanup.

## 3. Verification

- [x] 3.1 Run Ruff check/format, `ty check`, and the new unit suite.
- [x] 3.2 Validate the change with OpenSpec strict mode.
