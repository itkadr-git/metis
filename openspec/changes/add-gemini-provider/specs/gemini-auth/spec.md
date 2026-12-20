## ADDED Requirements

### Requirement: The client uses the Gemini CLI published installed-app identity

The Google OAuth client SHALL use the installed-app client id and client
secret published by `google-gemini/gemini-cli`
(`packages/core/src/code_assist/oauth2.ts`) together with the Gemini CLI scope
set (`https://www.googleapis.com/auth/cloud-platform`,
`https://www.googleapis.com/auth/userinfo.email`,
`https://www.googleapis.com/auth/userinfo.profile`). No other Google client
identity (including the Antigravity pair) SHALL be included in the module.

#### Scenario: Constants match the published Gemini CLI facts

- **GIVEN** the module constants
- **WHEN** they are compared against the Gemini CLI published pair and scope
  set
- **THEN** the client id, client secret and the three-scope set match exactly

### Requirement: Authorization URLs carry PKCE S256, offline access and state

`build_authorization_url` SHALL produce an
`https://accounts.google.com/o/oauth2/v2/auth` URL carrying
`response_type=code`, the Gemini CLI client id, the requested redirect URI, the
scope set, `access_type=offline`, the S256 `code_challenge`, its
`code_challenge_method` and the caller's `state`, and SHALL default the
redirect URI to the manual `https://codeassist.google.com/authcode` address.

#### Scenario: Manual-flow URL is fully parameterized

- **GIVEN** a state and a PKCE S256 challenge
- **WHEN** the authorization URL is built without a redirect override
- **THEN** the query carries the code response type, the Gemini CLI client id,
  the manual redirect URI, the full scope set, offline access, the challenge
  with method S256 and the state

#### Scenario: Loopback redirect replaces the manual one

- **GIVEN** a loopback redirect URI built for port 8765
- **WHEN** the authorization URL is built with that override
- **THEN** the query carries `http://127.0.0.1:8765/oauth2callback` and an
  overridden scope value is honored verbatim

### Requirement: The loopback redirect builder is pure and range-checked

`loopback_redirect_uri` SHALL return `http://127.0.0.1:<port>/oauth2callback`
for ports within 1..65535 and SHALL reject out-of-range ports before any I/O.

#### Scenario: Out-of-range loopback ports fail fast

- **GIVEN** port values 0, -1 and 65536
- **WHEN** a loopback redirect URI is requested
- **THEN** each request raises before any network or socket use

### Requirement: PKCE and state helpers match the Gemini CLI shapes

`generate_pkce_pair` SHALL return a verifier whose S256 challenge equals
`pkce_challenge(verifier)`, and `generate_state` SHALL return a unique
64-character hex value matching the Gemini CLI's 32-byte hex state.

#### Scenario: PKCE pair is internally consistent

- **GIVEN** a generated verifier and challenge
- **WHEN** the challenge is recomputed from the verifier
- **THEN** both values match, the verifier differs from the challenge and
  carries no padding characters

#### Scenario: State values are 64 hex characters and never repeat

- **GIVEN** two generated states
- **WHEN** their shape is inspected
- **THEN** each is 64 hex characters and the two values differ

### Requirement: Authorization-code exchange posts the PKCE grant to the token endpoint

`exchange_google_authorization_code` SHALL POST a form-encoded
`grant_type=authorization_code` request to
`https://oauth2.googleapis.com/token` carrying the code, the PKCE verifier,
the Gemini CLI client id and client secret and the redirect URI, SHALL fail
fast on a missing code or verifier before any network I/O, and SHALL reject a
success response without an access token as `invalid_response`.

#### Scenario: Exchange body and result match the Google contract

- **GIVEN** an authorization code, a verifier and a token response with access
  token, refresh token, scope and `expires_in`
- **WHEN** the code is exchanged with a fixed clock
- **THEN** the posted form carries the authorization-code grant fields with
  the default manual redirect unless overridden, and the result carries the
  access token, refresh token, scope and the naive-UTC expiry `now + expires_in`

#### Scenario: Missing code or verifier never reaches the network

- **GIVEN** an empty authorization code or an empty PKCE verifier
- **WHEN** the exchange is attempted
- **THEN** it raises `invalid_request` with no HTTP call issued

### Requirement: Refresh preserves the refresh token when the response omits it

Refreshing Google tokens SHALL POST the `refresh_token` grant with the stored
refresh token and the Gemini CLI client credentials, SHALL return the previous
refresh token whenever the response omits one, and SHALL yield no expiry when
`expires_in` is missing or zero.

#### Scenario: Rotation is honored when the server rotates

- **GIVEN** a refresh response carrying a new refresh token
- **WHEN** the tokens are refreshed
- **THEN** the result carries the new access and refresh tokens

#### Scenario: Preservation when the server omits the refresh token

- **GIVEN** a refresh response carrying only an access token
- **WHEN** the tokens are refreshed
- **THEN** the result keeps the refresh token that was sent

#### Scenario: Missing or zero expires_in yields no expiry

- **GIVEN** refresh responses without `expires_in` and with `expires_in` 0
- **WHEN** the tokens are refreshed
- **THEN** the result expiry is `None` in both cases

### Requirement: Rejected grants surface allowlisted codes with fixed messages

Rejected OAuth error codes SHALL surface as their allowlisted codes with fixed
messages, and unknown failures SHALL reduce to a status-derived code with a
generic fixed message. Server-provided `error_description` text, URLs and
tokens SHALL never appear in messages, logs or tracebacks.

#### Scenario: Invalid grant keeps its code and a fixed message

- **GIVEN** an error response with code `invalid_grant` and an
  `error_description` embedding credential-like text
- **WHEN** the exchange or refresh is processed
- **THEN** the error code is `invalid_grant`, the message is the fixed
  allowlisted message and the embedded text appears nowhere

#### Scenario: Unknown future error code stays generic

- **GIVEN** an error response with an unrecognized error code and HTTP 418
- **WHEN** the failure is mapped
- **THEN** the error code is `http_418` and the message is the generic fixed
  message

#### Scenario: Non-OAuth error bodies still reduce to the status code

- **GIVEN** HTTP 400 with an empty body and HTTP 500 with a body that is not a
  token payload
- **WHEN** each failure is mapped
- **THEN** the codes are `http_400` and `http_500` with the generic fixed
  message

### Requirement: A refresh without a stored token fails fast

Refreshing Google tokens without a stored refresh token SHALL raise before any
HTTP call.

#### Scenario: Empty refresh token fails fast

- **GIVEN** an empty stored refresh token
- **WHEN** a refresh is requested
- **THEN** it raises `invalid_request` before any HTTP call

### Requirement: All exchanges stay behind the egress opt-in guard

Every Google OAuth exchange SHALL be performed either through a resolved
upstream route or, only with `allow_direct_egress=True`, through the shared
pooled aiohttp session. Calling any exchange without a route and without the
opt-in SHALL fail fast before any network I/O.

#### Scenario: Direct egress without opt-in fails fast

- **GIVEN** no route and no `allow_direct_egress` opt-in
- **WHEN** the code exchange, refresh or userinfo lookup is called
- **THEN** each raises before contacting the network

### Requirement: Transport failures are fixed and credential-safe

Transport failures (connection, proxy, TLS, read, timeout) SHALL map to the
fixed `transport_error` code and message on both the direct and routed paths,
and logs SHALL record only the exception class name and request id.

#### Scenario: Transport failure carries no proxy credentials

- **GIVEN** a direct-egress call whose proxy raises with an exception text
  embedding the proxy URL and credentials
- **WHEN** the failure is mapped
- **THEN** the raised error has the `transport_error` code, its message is the
  fixed egress message, and neither the proxy URL nor the credentials appear in
  the message or the logs

#### Scenario: Routed transport failure carries the same fixed message

- **GIVEN** a routed exchange whose route client raises a transport error with
  credential-like text
- **WHEN** the failure is mapped
- **THEN** the raised error has the `transport_error` code and the fixed
  message, and the underlying text appears nowhere

### Requirement: Account identity is read from the userinfo endpoint

`fetch_google_user_identity` SHALL GET
`https://www.googleapis.com/oauth2/v2/userinfo` with the Bearer access token
and SHALL return the subject, email and name as typed identity values, mapping
a rejected token to `invalid_token` with a fixed message and a response
without any identity to `invalid_response`.

#### Scenario: Identity is parsed from a well-formed userinfo response

- **GIVEN** a userinfo response carrying the account id, email and name
- **WHEN** the identity is fetched
- **THEN** the request is a Bearer-authenticated GET of the userinfo URL and
  the result carries the subject, email and name

#### Scenario: Rejected access token is a fixed credential-safe failure

- **GIVEN** a userinfo response with HTTP 401 and error `invalid_token`
- **WHEN** the identity is fetched
- **THEN** the error code is `invalid_token` with the fixed message and any
  server-provided description text appears nowhere

#### Scenario: Identity-less responses are rejected

- **GIVEN** a userinfo response without an account id and without an email
- **WHEN** the identity is fetched
- **THEN** it fails as `invalid_response` with a fixed message
