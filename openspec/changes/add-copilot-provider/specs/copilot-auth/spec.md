## ADDED Requirements

### Requirement: Device authorization uses the public GitHub endpoints and the VS Code Copilot Chat identity

The Copilot device flow SHALL start at GitHub's device authorization endpoint
(`https://github.com/login/device/code`) as a form-encoded POST carrying the
public VS Code Copilot Chat client id (`Iv1.b507a08c87ecfe98`) and the
`read:user` scope with an `Accept: application/json` header, and SHALL return
the device code, user code, verification URL, poll interval and expiry from
the response.

#### Scenario: Device authorization offer is parsed

- **GIVEN** the GitHub device endpoint returns the full device authorization
  payload
- **WHEN** the device authorization is requested
- **THEN** the returned offer carries the device code, the user code, the
  verification URL, the interval and the expiry from the response

#### Scenario: Server error descriptions are never surfaced

- **GIVEN** the device endpoint returns an error whose `error_description`
  embeds credential-like text
- **WHEN** the request fails
- **THEN** the raised error carries a fixed message and the embedded text
  appears neither in the message nor in the logs

### Requirement: Device offer defaults and required fields follow RFC 8628

When the device response omits `interval` or `expires_in`, the RFC 8628
defaults (5 and 600 seconds) SHALL apply. A response missing the device
code, user code or verification URL SHALL fail as `invalid_response`.

#### Scenario: Missing interval and expiry fall back to the RFC defaults

- **GIVEN** the device endpoint returns `device_code`, `user_code` and
  `verification_uri` without `interval` or `expires_in`
- **WHEN** the device authorization is requested
- **THEN** the offer reports a 5-second interval and a 600-second expiry

#### Scenario: Missing required fields are rejected

- **GIVEN** a device response without the verification URL
- **WHEN** the device authorization is requested
- **THEN** it fails as `invalid_response` with a fixed message

### Requirement: Token polling returns a typed pending outcome for pending and slow down

Polling the token endpoint with the `urn:ietf:params:oauth:grant-type:
device_code` grant SHALL return a typed pending outcome for
`authorization_pending` and `slow_down`, preserving the difference so
callers can widen the interval, and SHALL stop with an error for
`access_denied` and `expired_token`.

#### Scenario: Pending polls keep going, denial stops the flow

- **GIVEN** a poll that answers `authorization_pending`, then `slow_down`,
  then `access_denied`
- **WHEN** each response is processed in order
- **THEN** the first two return pending outcomes with `slow_down` false then
  true, and the third raises an error whose code is `access_denied`

#### Scenario: Expired device code is a terminal error

- **GIVEN** a poll that answers `expired_token`
- **WHEN** the response is processed
- **THEN** the poll raises an error whose code is `expired_token` with a
  fixed message

#### Scenario: Body-carried errors are honored on HTTP 200

- **GIVEN** a poll response with HTTP status 200 whose body carries
  `authorization_pending`
- **WHEN** the response is processed
- **THEN** the error code is read from the payload regardless of the HTTP
  status and the poll returns a pending outcome instead of an error

### Requirement: The device flow mints a durable GitHub token

A successful poll SHALL return the durable GitHub user token with its token
type and granted scope, and the model SHALL carry optional `refresh_token`
and `expires_at` fields for a future GitHub refresh behavior that stay
unset while GitHub reports neither.

#### Scenario: The durable token defaults to no refresh fields

- **GIVEN** a token response carrying only the access token
- **WHEN** the response is processed
- **THEN** the result carries the durable token and `refresh_token` and
  `expires_at` are unset

### Requirement: A reported expiry is computed in naive UTC

The durable token's `expires_at` SHALL be the naive-UTC instant
`now + expires_in` only when the server reports a positive `expires_in`,
with the caller's clock (`now`) injectable for determinism, and a non-error
poll response without an access token SHALL fail as `invalid_response`.

#### Scenario: A reported expiry is computed in naive UTC

- **GIVEN** a token response with `expires_in` of 3600 seconds and `now`
  fixed to a known UTC instant
- **WHEN** the response is processed
- **THEN** `expires_at` equals that instant plus 3600 seconds, expressed in
  naive UTC

#### Scenario: Success response without an access token is rejected

- **GIVEN** a poll response without an `error` and without an access token
- **WHEN** the response is processed
- **THEN** the poll fails as `invalid_response` with a fixed message

### Requirement: Poll intervals widen on slow down

The next poll interval SHALL widen by five seconds per observed `slow_down`
response.

#### Scenario: Interval widens per slow down

- **GIVEN** a base interval and a count of observed `slow_down` responses
- **WHEN** the next interval is computed
- **THEN** it equals the base interval plus five seconds per `slow_down`

### Requirement: The session exchange turns the durable token into a short-lived Copilot session

Exchanging the durable GitHub token SHALL perform
`GET https://api.github.com/copilot_internal/v2/token` with a
`Bearer`-authenticated durable token, `Accept: application/json` and the
public VS Code Copilot Chat editor identity headers, and SHALL return the
short-lived session token, its `expires_at` as the naive-UTC instant of the
server's epoch second, the optional positive `refresh_in` hint as
`refresh_in_seconds` (unset when absent), and the Copilot API base from
`endpoints.api`.

#### Scenario: Session offer is parsed

- **GIVEN** the exchange endpoint returns the session token, an epoch
  `expires_at`, a `refresh_in` hint and `endpoints.api`
- **WHEN** the session exchange is requested
- **THEN** the result carries the session token, the naive-UTC `expires_at`,
  the refresh hint and the Copilot API base

#### Scenario: The refresh hint stays optional

- **GIVEN** an exchange response without `refresh_in`
- **WHEN** the session exchange is requested
- **THEN** the result reports `refresh_in_seconds` as unset

### Requirement: Incomplete session responses and missing tokens fail

An exchange response missing the session token, the Copilot API base or a
positive epoch expiry SHALL fail as `invalid_response` with a fixed
message, and an exchange requested without a durable token SHALL fail
before any network I/O.

#### Scenario: Missing required session fields are rejected

- **GIVEN** an exchange response without `endpoints.api`
- **WHEN** the session exchange is requested
- **THEN** it fails as `invalid_response` with a fixed message

#### Scenario: Empty durable token fails fast

- **GIVEN** an empty durable GitHub token
- **WHEN** a session exchange is requested
- **THEN** it raises before any HTTP call

### Requirement: All exchanges stay behind the egress opt-in guard

Every Copilot auth exchange SHALL be performed either through a resolved
upstream route or, only with `allow_direct_egress=True`, through the shared
pooled aiohttp session. Calling any exchange without a route and without the
opt-in SHALL fail fast before any network I/O.

#### Scenario: Direct egress without opt-in fails fast

- **GIVEN** no route and no `allow_direct_egress` opt-in
- **WHEN** any Copilot auth exchange is called
- **THEN** it raises before contacting the network

### Requirement: Response bodies are bounded

Every response body read SHALL be capped at a fixed size
(`COPILOT_MAX_RESPONSE_BYTES`); an oversized body SHALL fail as
`invalid_response` with a fixed message instead of being consumed unbounded.

#### Scenario: Oversized bodies are rejected

- **GIVEN** an exchange response whose body exceeds the size cap
- **WHEN** the session exchange is requested
- **THEN** it fails as `invalid_response` with the fixed size-limit message
  and the body content appears in neither the message nor the logs

### Requirement: Errors are fixed and credential-safe

Transport failures (connection, proxy, TLS, read, timeout) SHALL map to the
fixed `transport_error` code and message on both the direct and routed
paths, and logs SHALL record only the exception class name and request id.

#### Scenario: Transport failure carries no proxy credentials

- **GIVEN** a direct-egress request whose proxy raises with an exception
  text embedding the proxy URL and credentials
- **WHEN** the failure is mapped
- **THEN** the raised error has the `transport_error` code, its message is
  the fixed egress message, and neither the proxy URL nor the credentials
  appear in the message or the logs

#### Scenario: Exchange transport failures never leak the bearer token

- **GIVEN** a session exchange whose transport fails before a response
- **WHEN** the failure is mapped and logged
- **THEN** the durable GitHub token appears in neither the message nor the
  logs

### Requirement: Unknown OAuth errors reduce to status codes and fixed messages

OAuth error codes SHALL be matched against an allowlist of fixed messages,
with unknown failures reduced to a status-derived code and a generic fixed
message. Server-provided `error_description` text, GitHub API `message`
text, URLs and tokens SHALL never appear in messages, logs or tracebacks.

#### Scenario: Unknown future error code stays generic

- **GIVEN** an error response with an unrecognized error code and HTTP 418
- **WHEN** the failure is mapped
- **THEN** the error code is `http_418` and the message is the generic fixed
  message

#### Scenario: Free-text GitHub API messages are never echoed

- **GIVEN** a rejected session exchange whose body carries a free-text
  `message` field and HTTP 401
- **WHEN** the failure is mapped
- **THEN** the error code is `http_401` with a generic fixed message and the
  upstream text appears neither in the message nor in the logs
