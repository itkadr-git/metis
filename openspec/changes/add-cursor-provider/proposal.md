## Why

The Metis roadmap adds Cursor as a separate upstream account pool. The
account-provider framework already declares `cursor` with its own identity
family, but nothing in the codebase can authenticate a Cursor account or read
its usage: the first integration points are (1) turning a Cursor API key
(`crsr_...`) into a short-lived access token, (2) refreshing Cursor IDE
tokens, and (3) reading the current billing-period usage snapshot. Landing
them as one isolated client module keeps the provider boundary clean -- no
Cursor specifics leak into the OpenAI auth/usage machinery, and no request
serving arrives before the provider integration change that consumes this
client.

## What Changes

- **New isolated client** `app/core/clients/cursor.py` with three upstream
  exchanges against the public Cursor endpoints:
  - `exchange_user_api_key`: POST an empty JSON object to
    `https://api2.cursor.sh/auth/exchange_user_api_key` with the API key as
    the Bearer credential and `Connect-Protocol-Version: 1`, and return the
    response `accessToken`.
  - `refresh_ide_token`: POST the `refresh_token` grant with the fixed public
    Cursor application client id to `https://api2.cursor.sh/oauth/token`, and
    return `access_token`, `id_token` and `shouldLogout`; `shouldLogout=true`
    is reported as `should_logout=True` (refresh token invalid/expired
    upstream) instead of raising.
  - `fetch_current_period_usage`: POST an empty JSON object to the
    `aiserver.v1.DashboardService/GetCurrentPeriodUsage` Connect-RPC endpoint
    with the access token as the Bearer credential and
    `Connect-Protocol-Version: 1`, and parse the documented payload (billing
    cycle bounds as unix milliseconds, plan and spend-limit amounts in
    integer cents, percentages, enabled flag, display message).
- **Typed results**: frozen `CursorExchangeResult`,
  `CursorTokenRefreshResult`, and `CursorUsageSnapshot` (with pydantic
  `CursorPlanUsage` / `CursorSpendLimitUsage` blocks).
- **Fixed credential-safe errors**: `CursorClientError` whose message is a
  fixed, operation-specific string -- upstream error text is never carried,
  so a buggy or hostile endpoint cannot echo credential values. A typed error
  code passes through only when it matches a known Connect or OAuth protocol
  code, otherwise it degrades to `http_<status>` with the status preserved;
  tokens are never logged.
- **Bounded responses**: every response body read is capped at a fixed byte
  limit; an oversized body fails as an invalid response instead of being read
  unbounded.
- **Existing egress idioms**: exchanges run through the shared aiohttp
  session or a resolved upstream route, with direct egress behind the same
  `allow_direct_egress` opt-in guard as every other client.
- **Deterministic tests** under `tests/unit/test_cursor.py` using fake HTTP
  responses -- no network, no database, no live Cursor account.

Not in this change: request serving or inference against Cursor, account
persistence, dashboard/API surface, routing, selection, refresh schedulers,
new `CODEX_LB_*` settings, live credentials -- each arrives with the Cursor
integration change that consumes this client. The existing `CURSOR` provider
descriptor is unchanged (descriptor capability updates are part of the later
integration change).

## Capabilities

### New Capabilities

- `cursor-auth-usage`: the Cursor auth/usage client surface -- API key
  exchange, IDE token refresh with the logout signal, current-period usage
  parsing, bounded reads, the egress opt-in requirement, and credential-safe
  errors.

### Modified Capabilities

- (none)

## Impact

- Code: `app/core/clients/cursor.py` (new), `tests/unit/test_cursor.py`
  (new).
- OpenSpec: `openspec/changes/add-cursor-provider/` (new).
- No edits to existing files, no settings, no schema migration, no
  dashboard-visible surface, no routing, persistence or request-serving
  changes.
