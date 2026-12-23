## ADDED Requirements

### Requirement: The client uses the CLIProxyAPI-published Antigravity identity

The Antigravity client SHALL pin the installed-app client identity, callback
redirect, scope set, Google endpoints, daily Cloud Code base and `v1internal`
operation paths published by `router-for-me/CLIProxyAPI`
(`internal/auth/antigravity/constants.go`) as public constants. No other
Google client identity (including the Gemini CLI pair) SHALL be included in
the module.

#### Scenario: Constants match the published Antigravity facts

- **GIVEN** the module constants
- **WHEN** they are compared against the CLIProxyAPI published sources
- **THEN** the client id, client secret, callback port, scope set, endpoints,
  operation paths, eligibility mode and IDE type match exactly

### Requirement: Authorization URLs carry PKCE S256, offline access, consent and state

`build_authorization_url` SHALL produce an
`https://accounts.google.com/o/oauth2/v2/auth` URL carrying
`response_type=code`, the Antigravity client id, the requested redirect URI,
the scope set, `access_type=offline`, `prompt=consent`, the S256
`code_challenge` with `code_challenge_method=S256` and the caller's `state`,
SHALL default the redirect URI to the callback redirect of port `51121`, and
SHALL reject an empty state or challenge before any use.

#### Scenario: Default URL is fully parameterized

- **GIVEN** a state and a PKCE S256 challenge
- **WHEN** the authorization URL is built without overrides
- **THEN** the query carries the code response type, the Antigravity client
  id, the `http://localhost:51121/oauth-callback` redirect, the full scope
  set, offline access, the consent prompt, the challenge with method S256 and
  the state

#### Scenario: Overrides replace redirect, scope and client id

- **GIVEN** explicit redirect, scope and client-id overrides
- **WHEN** the authorization URL is built
- **THEN** the query carries the overridden values verbatim

#### Scenario: Empty state or challenge fails fast

- **GIVEN** an empty or blank state or an empty or blank code challenge
- **WHEN** the authorization URL is built
- **THEN** it raises before producing a URL

### Requirement: PKCE, state and redirect helpers are pure and deterministic

`generate_pkce_pair` SHALL return a 128-character base64url verifier generated
from 96 random bytes whose S256 challenge equals `pkce_challenge(verifier)`,
`generate_state` SHALL return a unique 64-character hex value, and
`callback_redirect_uri` SHALL return `http://localhost:<port>/oauth-callback`
for ports within 1..65535 and SHALL reject out-of-range ports before any I/O.

#### Scenario: PKCE pair is internally consistent

- **GIVEN** a generated verifier and challenge
- **WHEN** the challenge is recomputed from the verifier
- **THEN** both values match, the verifier is 128 characters and neither value
  carries padding characters

#### Scenario: State values are 64 hex characters and never repeat

- **GIVEN** two generated states
- **WHEN** their shape is inspected
- **THEN** each is 64 hex characters and the two values differ

#### Scenario: Out-of-range callback ports fail fast

- **GIVEN** port values 0, -1 and 65536
- **WHEN** a callback redirect URI is requested
- **THEN** each request raises before any network or socket use

### Requirement: Authorization-code exchange posts the PKCE grant to the token endpoint

`exchange_authorization_code` SHALL POST the form-encoded authorization-code
grant with the PKCE verifier to the token endpoint, SHALL fail fast on a
missing code or verifier before any network I/O, SHALL compute the expiry from
`expires_in` with an injectable clock, and SHALL reject a success response
without an access token as `invalid_response`.

#### Scenario: Exchange body and result match the Google contract

- **GIVEN** an authorization code, a verifier and a token response with access
  token, refresh token, scope and `expires_in`
- **WHEN** the code is exchanged with a fixed clock
- **THEN** the posted form carries the authorization-code grant fields with
  the default callback redirect unless overridden, and the result carries the
  access token, refresh token, scope and the naive-UTC expiry

#### Scenario: Missing code or verifier never reaches the network

- **GIVEN** an empty authorization code or an empty PKCE verifier
- **WHEN** the exchange is attempted
- **THEN** it raises `invalid_request` with no HTTP call issued

#### Scenario: Success without an access token is invalid

- **GIVEN** a 200 response without an access token
- **WHEN** the exchange is processed
- **THEN** it fails as `invalid_response` with a fixed message

### Requirement: Refresh preserves the refresh token when the response omits it

Refreshing Antigravity tokens SHALL POST the `refresh_token` grant with the
stored refresh token and the Antigravity client credentials, SHALL return the
previous refresh token whenever the response omits one, SHALL fail fast on an
empty stored refresh token before any network I/O, and SHALL yield no expiry
when `expires_in` is missing or zero.

#### Scenario: Rotation is honored when the server rotates

- **GIVEN** a refresh response carrying new access and refresh tokens
- **WHEN** the tokens are refreshed
- **THEN** the result carries the new access and refresh tokens

#### Scenario: Preservation when the server omits the refresh token

- **GIVEN** a refresh response carrying only an access token
- **WHEN** the tokens are refreshed
- **THEN** the result keeps the refresh token that was sent

#### Scenario: Empty refresh token fails fast

- **GIVEN** an empty stored refresh token
- **WHEN** a refresh is requested
- **THEN** it raises `invalid_request` before any HTTP call

### Requirement: Rejected grants surface a distinct lifecycle error

An upstream `invalid_grant` SHALL raise `AntigravityInvalidGrantError`, a
subclass of `AntigravityClientError`, with the `invalid_grant` code, a fixed
message and the preserved HTTP status. Other allowlisted OAuth codes SHALL
surface as `AntigravityClientError` with fixed messages; unknown failures
SHALL reduce to a status-derived code. Server-provided `error_description`
text, URLs and tokens SHALL never appear in messages, logs or tracebacks.

#### Scenario: Invalid grant keeps its code and a fixed message

- **GIVEN** an error response with code `invalid_grant` and an
  `error_description` embedding credential-like text
- **WHEN** the exchange or refresh is processed
- **THEN** the raised error is `AntigravityInvalidGrantError` with code
  `invalid_grant`, the fixed message and status 400, and the embedded text
  appears nowhere

#### Scenario: Allowlisted and unknown codes stay credential-safe

- **GIVEN** an `unauthorized_client` response and an unrecognized error code
  with HTTP 418
- **WHEN** each failure is mapped
- **THEN** the first keeps its code with a fixed message and the second
  reduces to `http_418` with a generic fixed message

### Requirement: loadCodeAssist posts the documented eligibility probe

`load_code_assist` SHALL POST the documented eligibility body to the daily
`loadCodeAssist` endpoint, SHALL attach the quota project only when it
normalizes to a usable project ID, and SHALL parse the normalized project and
tier metadata. A malformed payload SHALL fail as an invalid response.

#### Scenario: Body carries the eligibility probe without a project

- **GIVEN** no project argument
- **WHEN** the probe is executed
- **THEN** the body carries the IDE type and eligibility mode and no
  `cloudaicompanionProject` key

#### Scenario: Projects are normalized and placeholders dropped

- **GIVEN** a `projects/`-prefixed project and a local placeholder project
- **WHEN** each probe is executed
- **THEN** the prefixed project is sent stripped and the placeholder is
  omitted from the body and never reported as the result project

#### Scenario: Tier parsing falls back like upstream

- **GIVEN** responses with allowed tiers, only a current tier, and neither
- **WHEN** each response is parsed
- **THEN** the default tier is the default allowed tier, the current tier and
  `free-tier` respectively

### Requirement: onboardUser runs a bounded LRO that never duplicates the POST

`onboard_user` SHALL POST the onboarding operation exactly once, SHALL poll
the returned long-running operation until it completes with a project ID,
SHALL validate the operation name before polling, SHALL bound the operation
with one shared deadline and a poll-attempt cap, and SHALL NOT duplicate the
POST on ambiguous failures. Empty access tokens or tier IDs SHALL fail fast
before any network I/O.

#### Scenario: Completed operations return without polling

- **GIVEN** an onboardUser response with `done: true` and a project ID
- **WHEN** onboarding runs
- **THEN** exactly one POST is issued and the project ID is returned

#### Scenario: Pending operations poll the exact LRO URL

- **GIVEN** a pending response naming operation `operations/onboard-1` and a
  follow-up done response
- **WHEN** onboarding runs with no poll delay
- **THEN** the poll is a GET of
  `<daily base>/v1internal/operations/onboard-1` and the project ID is
  returned when done

#### Scenario: Hostile operation names are rejected

- **GIVEN** operation names containing traversal segments, query strings or
  spaces
- **WHEN** the poll URL is built
- **THEN** it fails as an invalid response and no second request is issued

#### Scenario: Deadline exhaustion stops without a duplicate POST

- **GIVEN** a pending initial response and a zero operation deadline
- **WHEN** onboarding runs
- **THEN** it fails as `deadline_exceeded` with only the initial POST issued

### Requirement: fetchAvailableModels returns the per-account catalog

`fetch_available_models` SHALL POST to the daily
`/v1internal:fetchAvailableModels` endpoint a JSON body carrying `project`
only when the caller's project normalizes to a usable project ID, SHALL
return the catalog model IDs and the web-search model IDs as sorted and
order-preserving tuples respectively, SHALL accept an empty catalog, and SHALL
reject a non-object `models` block, a non-list `webSearchModelIds` block or a
non-object payload as an invalid response.

#### Scenario: Catalog parsing preserves the documented shapes

- **GIVEN** a response with a `models` object and a `webSearchModelIds` list
- **WHEN** the catalog is fetched
- **THEN** the model IDs are sorted and unique and the web-search IDs keep
  their response order

#### Scenario: Malformed catalog payloads are rejected

- **GIVEN** a `models` array, a string `webSearchModelIds` and a null payload
- **WHEN** each response is parsed
- **THEN** each fails as `invalid_response` with a fixed message

### Requirement: retrieveUserQuotaSummary requires a project and parses buckets and metrics

`fetch_quota_summary` SHALL POST to the daily
`/v1internal:retrieveUserQuotaSummary` endpoint a JSON body carrying the
trimmed `project`, SHALL fail fast on an empty project or access token before
any network I/O, SHALL parse quota buckets from `groups[].buckets[]` (camelCase
and snake_case field variants, numeric or numeric-string remaining fractions)
and named metrics from the `summary` block, and SHALL reject a response
carrying neither buckets nor metrics as an invalid response.

#### Scenario: Bucket and metric parsing covers the documented variants

- **GIVEN** a response with nested and flat model buckets, a numeric-string
  remaining fraction, a reset-time-only bucket and a summary metric list with
  an invalid entry
- **WHEN** the quota summary is fetched
- **THEN** the usable buckets and metrics are parsed with typed fields and the
  invalid summary entry is skipped

#### Scenario: Empty project or token fails fast

- **GIVEN** an empty project or an empty access token
- **WHEN** the quota summary is requested
- **THEN** it raises `invalid_request` with no HTTP call issued

#### Scenario: Quota-less responses are rejected

- **GIVEN** a response with empty groups and summary
- **WHEN** the quota summary is fetched
- **THEN** it fails as `invalid_response` with a fixed message

### Requirement: Terms-of-Service violations surface a distinct lifecycle error

A Google RPC error envelope carrying a terminal Terms-of-Service `ErrorInfo`
reason SHALL raise `AntigravityTOSViolationError`, a subclass of
`AntigravityClientError`, with a fixed message and the preserved HTTP status.
Other Cloud Code failures SHALL surface as `AntigravityClientError` with
protocol-derived codes and fixed messages; upstream message text SHALL never
be echoed.

#### Scenario: TOS reasons stop the caller with a typed error

- **GIVEN** HTTP 403 responses whose error details carry `TOS_VIOLATION` and
  `WORKSPACE_TOS_VIOLATION_CONTACT_SUPPORT`
- **WHEN** the probes are processed
- **THEN** each raises `AntigravityTOSViolationError` with code `tos_violation`
  and the fixed message, and neither the upstream message nor the reason
  identifier appears in the message

#### Scenario: Non-TOS failures keep protocol codes

- **GIVEN** a 403 response with status `PERMISSION_DENIED` and a 502 response
  with an HTML body
- **WHEN** each failure is mapped
- **THEN** the codes are `PERMISSION_DENIED` and `http_502` with the fixed
  per-operation message

#### Scenario: In-band RPC errors fail like HTTP errors

- **GIVEN** a 200 response carrying an `error` envelope with a status
  identifier
- **WHEN** the probe is processed
- **THEN** it fails as `AntigravityClientError` with the RPC status identifier
  as the code, the fixed message and status 200

### Requirement: All exchanges stay behind the egress opt-in guard

Every Antigravity exchange SHALL be performed either through a resolved
upstream route or, only with `allow_direct_egress=True`, through the shared
pooled aiohttp session. Calling any exchange without a route and without the
opt-in SHALL fail fast before any network I/O.

#### Scenario: Direct egress without opt-in fails fast

- **GIVEN** no route and no `allow_direct_egress` opt-in
- **WHEN** the code exchange, refresh, loadCodeAssist probe, onboarding,
  available-models fetch or quota summary fetch is called
- **THEN** each raises before contacting the network

### Requirement: Transport failures are fixed and credential-safe

Transport failures (connection, proxy, TLS, read, timeout) SHALL map to the
fixed `transport_error` code and message on both the direct and routed paths,
and logs SHALL record only the exception class name and request id. Success
paths SHALL never write token values to logs.

#### Scenario: Transport failure carries no proxy credentials

- **GIVEN** a direct-egress call whose proxy raises with an exception text
  embedding the proxy URL and credentials
- **WHEN** the failure is mapped
- **THEN** the raised error has the `transport_error` code, its message is the
  fixed egress message, and neither the proxy URL nor the credentials appear in
  the message or the logs

#### Scenario: Routed transport failure carries the same fixed message

- **GIVEN** a routed probe whose route client raises a transport error with
  credential-like text
- **WHEN** the failure is mapped
- **THEN** the raised error has the `transport_error` code and the fixed
  message, and the underlying text appears nowhere

#### Scenario: Success logs stay token-free

- **GIVEN** successful refresh and catalog fetches
- **WHEN** the log capture is inspected
- **THEN** neither the access token nor the refresh token appears in any log
  line

### Requirement: Response bodies are read with a bounded cap

Every Antigravity response body SHALL be read through a fixed 1 MiB cap; an
oversized body SHALL fail as an invalid response on both the direct and routed
paths, and a non-JSON success payload SHALL fail as an invalid response with a
fixed message that does not echo the body.

#### Scenario: Oversized bodies fail on both paths

- **GIVEN** a direct response and a routed response each exceeding the byte
  cap
- **WHEN** each is read
- **THEN** both fail as `invalid_response` with the size-limit message

#### Scenario: Non-JSON success payloads stay credential-safe

- **GIVEN** a 200 response with an HTML body
- **WHEN** the probe is processed
- **THEN** it fails as `invalid_response` and the body text appears nowhere
