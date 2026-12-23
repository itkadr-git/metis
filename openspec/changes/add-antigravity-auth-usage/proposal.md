## Why

The Metis 1.30 roadmap adds Antigravity as a separate upstream account pool.
The account-provider framework already declares the Google identity family, and
`google_oauth.py` explicitly excludes the Antigravity client identity, but
nothing in the codebase can obtain Antigravity credentials or read Antigravity
account state: the first integration points are (1) the PKCE
authorization-code flow with the published Antigravity client identity,
(2) the daily Cloud Code `loadCodeAssist` probe that resolves the quota
project and tiers, (3) the `onboardUser` long-running operation that provisions
a project, and (4) the `fetchAvailableModels` and
`retrieveUserQuotaSummary` usage probes. Landing them as one isolated client
module keeps the provider boundary clean -- no Antigravity specifics leak into
the Google/Gemini or OpenAI auth machinery -- while the later layers
(persistence, callback serving, routing, selection) are designed against a
stable typed surface.

## What Changes

- **New isolated client** `app/core/clients/antigravity.py` with the public
  integration facts pinned from `router-for-me/CLIProxyAPI`
  (`internal/auth/antigravity/constants.go`, `auth.go`,
  `cloudcode_probe.go`): the installed-app client id/secret pair, callback
  port 51121 with the `http://localhost:51121/oauth-callback` redirect, the
  six-scope set, Google's authorization/token endpoints, the daily
  `https://daily-cloudcode-pa.googleapis.com` Cloud Code base with the
  `v1internal` operation paths (`:loadCodeAssist`, `:onboardUser`,
  `:fetchAvailableModels`, `:retrieveUserQuotaSummary`), the
  `FULL_ELIGIBILITY_CHECK` mode and the `ANTIGRAVITY` IDE type.
- **PKCE authorization flow**: a pure authorization-URL builder
  (`access_type=offline`, `prompt=consent`, S256 challenge, state), a 96-byte
  base64url PKCE verifier/challenge pair (the upstream `GeneratePKCECodes`
  shape), hex state generation, and the loopback redirect builder. No callback
  server, no browser launch, no persistence.
- **Token exchange and refresh**: the authorization-code grant (fast-fail on a
  missing code or verifier) and the refresh grant, both as form posts to
  Google's token endpoint; refresh preserves the previous refresh token when
  the response omits one; expiry is computed once from `expires_in` in naive
  UTC with an injectable clock.
- **Daily Cloud Code probes**: `loadCodeAssist` posts the documented
  eligibility body (with an optional normalized `cloudaicompanionProject`) and
  parses the quota project, current/paid/default tiers; `onboardUser` runs the
  documented LRO (one POST, then bounded GET polls of the strictly validated
  operation name under one shared deadline, never a duplicate POST on an
  ambiguous failure); `fetchAvailableModels` returns the catalog model IDs and
  web-search model IDs; `retrieveUserQuotaSummary` requires a project and
  parses `groups[].buckets[]` plus the `summary` metric block.
- **Distinct lifecycle error types**: `AntigravityInvalidGrantError` for a
  rejected authorization code or refresh token (`invalid_grant`) and
  `AntigravityTOSViolationError` for a Terms-of-Service violation reason
  (`TOS_VIOLATION`, `TOS_VIOLATION_CONTACT_SUPPORT`,
  `WORKSPACE_TOS_VIOLATION_CONTACT_SUPPORT`) in a Google RPC error envelope, so
  callers can drive account lifecycle without string matching.
- **Fixed credential-safe errors and bounded reads**: every error message is a
  repository constant (upstream `error_description`, RPC `message` text, URLs
  and transport exception text are never echoed; logs carry only the exception
  class name and request id); every response body read is capped at 1 MiB and
  an oversized body fails as an invalid response.
- **Existing egress idioms**: probes run through the shared aiohttp session or
  a resolved upstream route, with direct egress behind the same
  `allow_direct_egress` opt-in guard as every other client.
- **Deterministic tests** under `tests/unit/test_antigravity.py` using fake
  HTTP responses -- no network, no database, no live accounts or secrets.

Not in this change: request serving or inference against Antigravity, account
persistence, promo or quota persistence, the loopback callback server, the
dashboard/API surface, routing, selection, refresh schedulers, AICode
downscoped-token exchanges, deep per-model capability parsing, new
`CODEX_LB_*` settings, live credentials -- each arrives with the Antigravity
integration change that consumes this client.

## Capabilities

### New Capabilities

- `antigravity-auth-usage`: the Antigravity auth/usage client surface --
  published client identity constants, PKCE authorization URL and token
  exchange/refresh, daily Cloud Code probes (loadCodeAssist, onboardUser LRO,
  available models, quota summary), the distinct lifecycle error types,
  bounded reads, the egress opt-in requirement, and credential-safe errors.

### Modified Capabilities

- (none)

## Impact

- Code: `app/core/clients/antigravity.py` (new),
  `tests/unit/test_antigravity.py` (new).
- OpenSpec: `openspec/changes/add-antigravity-auth-usage/` (new).
- No edits to existing files, no settings, no schema migration, no
  dashboard-visible surface, no routing, persistence or request-serving
  changes.
