## 1. Client module

- [x] 1.1 Add `app/core/clients/cursor.py` with the pinned public endpoint
  constants (exchange, oauth token, dashboard usage RPC, base URL, public
  client id, Connect protocol version) and the frozen result models
  (`CursorExchangeResult`, `CursorTokenRefreshResult`, `CursorUsageSnapshot`
  with the `CursorPlanUsage`/`CursorSpendLimitUsage` blocks).
- [x] 1.2 Implement `exchange_user_api_key`, `refresh_ide_token` and
  `fetch_current_period_usage` over the shared session or a resolved route,
  with the direct-egress opt-in guard, bounded response reads, and fixed
  credential-safe error mapping.
- [x] 1.3 Implement the shared Connect-JSON header builder, the allowlisted
  upstream error-code extraction with fixed per-operation messages (Connect
  and OAuth envelopes), and the unix-millisecond cycle-bound parser.

## 2. Tests

- [x] 2.1 Cover the exchange contract: URL, Bearer key and Connect headers,
  empty JSON body, access-token parse, upstream rejection mapping with no
  key leakage, non-JSON rejection, missing-token rejection, base-URL
  normalization, and the routed path reusing a supplied transport client.
- [x] 2.2 Cover refresh semantics: refresh-grant body with the public client
  id and no Authorization header, rotated tokens, `shouldLogout=true`
  reported without raising, missing access token rejection, OAuth error
  mapping, and the transport failure mapping with secret-free message and
  logs.
- [x] 2.3 Cover usage parsing: documented payload into the typed snapshot,
  numeric and string cycle bounds, unknown-field tolerance, missing and
  malformed `planUsage` rejection, Connect error mapping, oversized-body
  rejection, and header/body assertions.
- [x] 2.4 Cover the egress guard for all three exchanges failing fast
  without route or opt-in.
- [x] 2.5 Regression-cover echoed credentials: upstream `message`,
  `error_description`, `code`, and non-JSON bodies embedding the API key,
  refresh token or access token assert the fixed message, allowlisted-code
  passthrough only, preserved status, and absence from exceptions and logs.

## 3. Verification

- [x] 3.1 Run Ruff check/format, `ty check`, and the new unit suite.
- [x] 3.2 Validate this change and its canonical `cursor-auth-usage` spec in
  OpenSpec strict mode. The full canonical tree passes in CI's non-strict
  mode; strict mode still rejects the same 60 pre-existing specs as on the
  clean base (`c055acf`).
