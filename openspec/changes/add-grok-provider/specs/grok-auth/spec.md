## ADDED Requirements

### Requirement: Device authorization uses the public xAI endpoints and Grok CLI identity

The Grok device flow SHALL start at xAI's device authorization endpoint
(`https://auth.x.ai/oauth2/device/code`) as a form-encoded POST carrying the
public Grok CLI client id and the Grok CLI scope set (`openid profile email
offline_access grok-cli:access api:access`), and SHALL return the device
code, user code, verification URL, poll interval and expiry from the
response.

#### Scenario: Device authorization offer is parsed

- **GIVEN** the xAI device endpoint returns the full device authorization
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

Polling the token endpoint (`https://auth.x.ai/oauth2/token`) with the
`urn:ietf:params:oauth:grant-type:device_code` grant SHALL return a typed
pending outcome for `authorization_pending` and `slow_down`, preserving the
difference so callers can widen the interval, and SHALL stop with an error
for `access_denied` and `expired_token`.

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

### Requirement: Poll intervals widen on slow down and tokenless successes fail

The next poll interval SHALL widen by five seconds per observed `slow_down`
response. A non-error poll response without an access token SHALL fail as
`invalid_response`.

#### Scenario: Interval widens per slow down

- **GIVEN** a base interval and a count of observed `slow_down` responses
- **WHEN** the next interval is computed
- **THEN** it equals the base interval plus five seconds per `slow_down`

#### Scenario: Success response without an access token is rejected

- **GIVEN** a poll response without an `error` and without an access token
- **WHEN** the response is processed
- **THEN** the poll fails as `invalid_response` with a fixed message

### Requirement: Refresh preserves the refresh token when the response omits it

Refreshing xAI tokens SHALL POST the `refresh_token` grant with the stored
refresh token, SHALL require an access token in the response, and SHALL
return the previous refresh token whenever the response omits one.

#### Scenario: Rotation is honored when the server rotates

- **GIVEN** a refresh response carrying a new refresh token
- **WHEN** the tokens are refreshed
- **THEN** the result carries the new access and refresh tokens

#### Scenario: Preservation when the server omits the refresh token

- **GIVEN** a refresh response carrying only an access token
- **WHEN** the tokens are refreshed
- **THEN** the result keeps the refresh token that was sent

### Requirement: Rejected refreshes surface allowlisted codes with fixed messages

A rejected refresh token (`invalid_grant`) SHALL surface as its allowlisted
error code with a fixed message, and a refresh call without a stored refresh
token SHALL fail before any network I/O.

#### Scenario: Invalid grant keeps its code and a fixed message

- **GIVEN** a refresh response with error `invalid_grant`
- **WHEN** the tokens are refreshed
- **THEN** the error code is `invalid_grant` and the message is fixed

#### Scenario: Empty refresh token fails fast

- **GIVEN** an empty stored refresh token
- **WHEN** a refresh is requested
- **THEN** it raises before any HTTP call

### Requirement: Token expiry is computed from expires_in in naive UTC

A token result SHALL expose `expires_at` as the naive-UTC instant
`now + expires_in` for a positive `expires_in`, and `None` when the server
omits or zeroes it. The caller's clock (`now`) MAY be injected for
determinism.

#### Scenario: Expiry follows the server lifetime from the injected clock

- **GIVEN** a token response with `expires_in` of 3600 seconds and `now`
  fixed to a known UTC instant
- **WHEN** the tokens are parsed
- **THEN** `expires_at` equals that instant plus 3600 seconds, expressed in
  naive UTC

### Requirement: All exchanges stay behind the egress opt-in guard

Every xAI OAuth exchange SHALL be performed either through a resolved
upstream route or, only with `allow_direct_egress=True`, through the shared
pooled aiohttp session. Calling any exchange without a route and without the
opt-in SHALL fail fast before any network I/O.

#### Scenario: Direct egress without opt-in fails fast

- **GIVEN** no route and no `allow_direct_egress` opt-in
- **WHEN** any xAI OAuth exchange is called
- **THEN** it raises before contacting the network

### Requirement: Errors are fixed and credential-safe

Transport failures (connection, proxy, TLS, read, timeout) SHALL map to the
fixed `transport_error` code and message on both the direct and routed
paths, and logs SHALL record only the exception class name and request id.

#### Scenario: Transport failure carries no proxy credentials

- **GIVEN** a direct-egress POST whose proxy raises with an exception text
  embedding the proxy URL and credentials
- **WHEN** the failure is mapped
- **THEN** the raised error has the `transport_error` code, its message is
  the fixed egress message, and neither the proxy URL nor the credentials
  appear in the message or the logs

### Requirement: Unknown OAuth errors reduce to status codes and fixed messages

OAuth error codes SHALL be matched against an allowlist of fixed messages,
with unknown failures reduced to a status-derived code and a generic fixed
message. Server-provided `error_description` text, URLs and tokens SHALL
never appear in messages, logs or tracebacks.

#### Scenario: Unknown future error code stays generic

- **GIVEN** an error response with an unrecognized error code and HTTP 418
- **WHEN** the failure is mapped
- **THEN** the error code is `http_418` and the message is the generic fixed
  message

### Requirement: Account claims are extracted without exposing the token

The client SHALL decode an xAI JWT payload without signature verification
and return the subject, email, name and expiry claims as typed values with a
naive-UTC expiry.

#### Scenario: Claims are read from a well-formed token

- **GIVEN** a well-formed JWT with `sub`, `email`, `name` and `exp`
- **WHEN** the claims helper runs
- **THEN** it yields the identity claims with a naive-UTC expiry

#### Scenario: Malformed tokens yield empty claims

- **GIVEN** malformed inputs (empty string, missing payload, non-JSON
  payload, wrong claim types)
- **WHEN** the claims helper runs over each input
- **THEN** every input yields empty claims

### Requirement: The token itself is never echoed

The xAI token SHALL never appear in any returned claims value, log line or
error message produced by the client.

#### Scenario: Claims never contain the token

- **GIVEN** a well-formed JWT
- **WHEN** the claims helper runs
- **THEN** no returned field equals the token
