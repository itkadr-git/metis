# Cursor Auth and Usage

## Purpose

Define the Cursor client contract for personal owner verification, exchanging API keys, refreshing IDE tokens and reading current billing-period usage.

## Requirements

### Requirement: Cursor user key owner is verified before exchange

The client SHALL authenticate a bounded, redirect-free `GET https://api.cursor.com/v1/me` with the supplied personal Bearer key under the same egress and error-safety policy as the exchange. It SHALL accept only a positive integer `userId` in the safe integer range, plus an optional well-formed `userEmail` for display. It SHALL NOT return raw upstream text, key metadata or a secret.

#### Scenario: Personal key returns an owner

- **WHEN** the service responds with a positive user ID, an email and key metadata
- **THEN** only the user ID and the validated email are retained and no key metadata is returned

#### Scenario: Missing or malformed user identity

- **WHEN** a team or service credential omits the user ID or the ID is malformed
- **THEN** the client reports a fixed identity error without using email as a fallback

#### Scenario: A redirect or rejection stops verification

- **WHEN** the identity endpoint redirects or rejects the key
- **THEN** no credentials are forwarded to a redirect target and the failure contains no upstream text

### Requirement: API key exchange targets the documented Cursor endpoint

The client SHALL exchange a Cursor API key for an access token by POSTing an
empty JSON object to `<base>/auth/exchange_user_api_key` with the API key as
the Bearer credential and the Connect protocol header, and SHALL return the
response's `accessToken`. A success response without a nonempty `accessToken`
string SHALL fail as `invalid_response`.

#### Scenario: Successful exchange returns the access token

- **WHEN** the endpoint answers 200 with `{"accessToken": "<jwt>"}`
- **THEN** the exchange result carries that access token
- **AND** the request carried the Bearer API key, the JSON content type, the
  Connect protocol header, and an empty JSON body

#### Scenario: Rejection carries the typed code with a fixed message

- **GIVEN** the endpoint answers 401 with `{"code": "unauthenticated",
  "message": "invalid api key <api key>"}`
- **WHEN** the exchange fails
- **THEN** the raised error carries status 401, the `unauthenticated` code and
  the fixed exchange failure message
- **AND** neither the upstream message text nor the API key value appears in
  the error or any log record

#### Scenario: Unknown upstream code degrades to the status code

- **WHEN** the endpoint answers with an error whose `code` is not a known
  protocol error code
- **THEN** the raised error carries the `http_<status>` code and the fixed
  message while the HTTP status is preserved

#### Scenario: Non-JSON rejection falls back to a status-derived code

- **WHEN** the endpoint answers 502 with an HTML body
- **THEN** the raised error carries status 502 and the code `http_502`

#### Scenario: Base URL defaults and tolerates overrides

- **WHEN** no base URL override is supplied, and when an override carries a
  trailing slash
- **THEN** the default base URL is `https://api2.cursor.sh` and the override
  is normalized before the endpoint path is appended

### Requirement: IDE token refresh reports the logout requirement

The client SHALL refresh Cursor IDE tokens by POSTing the `refresh_token`
grant with the fixed public Cursor application client id to
`<base>/oauth/token`, and SHALL return the response's tokens together with
its `shouldLogout` flag. A true flag SHALL be returned as `should_logout=true`
instead of raising, so the caller can force reauthentication; a logged-in
response without a nonempty access token SHALL fail as `invalid_response`.

#### Scenario: Successful refresh keeps the caller logged in

- **WHEN** the endpoint answers 200 with `access_token`, `id_token`, and
  `shouldLogout: false`
- **THEN** the result carries the tokens with `should_logout=false`
- **AND** the request carried the refresh grant body and no `Authorization`
  header

#### Scenario: Revoked refresh token signals logout without raising

- **WHEN** the endpoint answers 200 with empty tokens and
  `shouldLogout: true`
- **THEN** the result reports `should_logout=true` with the empty tokens
  instead of raising

#### Scenario: OAuth rejection is mapped

- **WHEN** the endpoint answers 400 with `{"error": "invalid_grant",
  "error_description": "token expired <refresh token>"}`
- **THEN** the raised error carries status 400, the `invalid_grant` code and
  the fixed refresh failure message
- **AND** the upstream description text appears in neither the error nor any
  log record

### Requirement: Current period usage is parsed from the dashboard Connect RPC

The client SHALL fetch usage by POSTing an empty JSON object to
`<base>/aiserver.v1.DashboardService/GetCurrentPeriodUsage` with the access
token as the Bearer credential and the Connect protocol header, and SHALL
parse the response into a typed snapshot. A 200 response whose `planUsage`
block is missing or malformed SHALL fail as `invalid_response`.

#### Scenario: Documented payload parses into a snapshot

- **WHEN** the endpoint answers 200 with the documented usage payload
- **THEN** the snapshot carries the cycle bounds as integer unix
  milliseconds (accepting numeric strings), plan amounts as integer cents,
  the percentages as floats, the optional spend-limit block with its limit
  type, the enabled flag and the display message
- **AND** unknown fields are ignored

#### Scenario: An out-of-range optional cycle bound is omitted

- **WHEN** a numeric cycle bound is outside the JavaScript Date range of
  ±8,640,000,000,000,000 milliseconds
- **THEN** the snapshot carries `None` for that optional bound and retains the
  remaining valid usage fields

#### Scenario: A plan amount outside the safe integer range fails closed

- **WHEN** a plan amount is outside ±9,007,199,254,740,991 cents
- **THEN** the fetch raises an `invalid_response` error instead of returning
  numeric data the dashboard cannot represent exactly

#### Scenario: Missing plan usage fails closed

- **WHEN** the endpoint answers 200 without a `planUsage` object
- **THEN** the fetch raises an `invalid_response` error naming the missing
  block instead of fabricating a snapshot

#### Scenario: Connect rejection keeps its code

- **WHEN** the endpoint answers 429 with `{"code": "resource_exhausted",
  "message": "slow down"}`
- **THEN** the raised error carries status 429, the `resource_exhausted` code
  and the fixed usage-fetch failure message

### Requirement: Response reads are bounded and oversized bodies fail closed

The client SHALL buffer at most the fixed byte limit per Cursor response
body. At that limit it MAY read one byte without buffering it to confirm EOF.
If the body exceeds the limit, the client SHALL raise `invalid_response`
regardless of status.

#### Scenario: Oversized success body is rejected

- **WHEN** a 200 response body exceeds the fixed byte limit
- **THEN** the call raises an `invalid_response` error naming the size limit
  after reading at most one byte past the cap

#### Scenario: An exact-limit body with delayed EOF is accepted

- **WHEN** a valid 200 response body is exactly at the limit and EOF is not
  visible until the next read
- **THEN** the empty probe confirms EOF and the client parses the body

### Requirement: All exchanges stay behind the egress opt-in guard

Every Cursor exchange SHALL be performed either through a resolved upstream
route (with the caller optionally supplying the route transport client) or,
only with `allow_direct_egress=True`, through the shared pooled aiohttp
session. Calling any exchange without a route and without the opt-in SHALL
fail fast before any network I/O.

#### Scenario: Direct egress without opt-in fails fast

- **GIVEN** no route and no `allow_direct_egress` opt-in
- **WHEN** the exchange, refresh, or usage fetch is called
- **THEN** it raises before contacting the network

#### Scenario: Routed exchange reuses the supplied transport client

- **WHEN** the exchange runs through a route with a supplied transport
  client
- **THEN** the request is a POST to the exchange URL carrying the route, the
  Bearer header and the Connect protocol header
- **AND** the supplied client remains owned by the caller and is not closed
  by the exchange

### Requirement: Transport failures and logs are credential safe

Transport failures SHALL map to the fixed `transport_error` code and a fixed
credential-free message, unchained from the transport exception. Failure logs
SHALL carry only the operation, request id, status and exception class name,
and token values SHALL never appear in messages or logs. Upstream error text
SHALL never be carried in a message; an upstream code SHALL pass through only
when it matches a known protocol error code, else it degrades to
`http_<status>`.

#### Scenario: Transport failure carries no proxy credentials

- **GIVEN** a direct-egress POST whose transport raises with an exception
  text embedding a proxied URL and credentials
- **WHEN** the failure is mapped
- **THEN** the raised error has the `transport_error` code and the fixed
  message
- **AND** neither the embedded text nor the refresh token appears in the
  error or the logs

#### Scenario: Upstream error text echoing a credential is never carried

- **GIVEN** an upstream rejection whose `message`, `error_description`, or
  `code` embeds the credential that was sent
- **WHEN** the failure is mapped
- **THEN** the error message is the fixed operation message, a code passes
  through only when it is a known protocol code, and the credential appears
  in neither the error nor any log record

### Requirement: Browser approval runs under the initiating dashboard administrator

Browser login SHALL start only on an explicit protected dashboard request. Each start, poll and cancellation SHALL require a preset administrator with write access. Every flow SHALL be scoped to its initiator and session, opaque, bounded in number and time, and usable for at most one onboarding. A foreign or lost flow SHALL be indistinguishable from an unknown one.

#### Scenario: Approve with Cursor and import once

- **WHEN** an administrator starts a login and confirms with Cursor in a browser
- **THEN** the initiating session can poll and complete one verified personal-key onboarding with the same owner, usage and audit rules as the manual route
- **AND** repeated or simultaneous polls cannot repeat the exchange or persistence

#### Scenario: Reject cross-session actions

- **WHEN** another session attempts to poll or cancel using a valid flow ID
- **THEN** the request receives the unknown-flow response and the original session retains control

#### Scenario: Cancel, expire or stop before persistence

- **WHEN** a pending approval is cancelled, times out or the application shuts down
- **THEN** its helper is stopped, late results are discarded and no provider account or successful onboarding audit is created

### Requirement: Browser authorization isolates the vendor credential

Metis SHALL use the supported SDK login with browser confirmation, disabled credential persistence and private bounded communication. Only a validated Cursor HTTPS approval link and timing/flow metadata MAY be returned on start. The API SHALL NOT expose a vendor key, token or helper diagnostics. Responses SHALL disallow caching and application logs SHALL exclude links, credentials and provider error text.

#### Scenario: No supported helper is available

- **WHEN** an operator requests browser login without the runtime or SDK
- **THEN** an actionable fixed error is returned and manual key import remains available

#### Scenario: Malformed helper messages fail closed

- **WHEN** the helper returns an oversized message, an untrusted link or a malformed credential
- **THEN** the flow fails safely and no credential is imported or returned

### Requirement: Cursor model discovery uses the verified personal credential

Cursor discovery SHALL make a bounded redirect-free `GET https://api.cursor.com/v1/models` with the same personal Bearer key used for identity verification and the existing egress guard. It SHALL accept only a nonempty bounded inventory of unique, safe base IDs from `items`. It SHALL NOT publish aliases, variant names, descriptions, arbitrary fields, credential reflections or models requiring Max mode.

#### Scenario: An SDK catalog contains aliases and variants

- **WHEN** a valid catalog contains a base ID with optional variants and aliases
- **THEN** discovery yields only the base ID and requests no additional token exchange or inference

#### Scenario: Discovery cannot establish a usable inventory

- **WHEN** the endpoint redirects, fails, returns an oversized, malformed or duplicate inventory, reflects the credential in an ID, or has no eligible IDs
- **THEN** the connection fails without exposing provider text or forwarding credentials to a redirect target
