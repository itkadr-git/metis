## 1. Client module

- [x] 1.1 Add `app/core/clients/copilot_oauth.py` with the Copilot auth
  constants (GitHub device/token endpoint paths, public VS Code Copilot Chat
  client id, `read:user` scope, session-exchange path and editor headers) and
  the frozen result models (`CopilotDeviceCode`, `GitHubTokens`,
  `CopilotDevicePending`, `CopilotSessionToken`).
- [x] 1.2 Implement `request_github_device_code`, `poll_github_device_token`
  and `exchange_copilot_session_token` over the shared session or a resolved
  route, with the direct-egress opt-in guard and fixed credential-safe error
  mapping.
- [x] 1.3 Implement the durable-token model with reserved refresh fields,
  body-carried error handling regardless of HTTP status, naive-UTC expiry
  computation with injectable `now`, the `slow_down` interval helper, and the
  bounded response reader.

## 2. Tests

- [x] 2.1 Cover the device-code request contract: form body (client id,
  scope), URL and Accept header, RFC-default interval/expiry, missing-field
  rejection, and base/client-id/scope overrides.
- [x] 2.2 Cover poll semantics: `authorization_pending`/`slow_down` pending
  outcomes on HTTP 200 and 400, `access_denied`/`expired_token` stops with
  fixed messages, unknown error codes, missing-token rejection, and no echo
  of server `error_description`.
- [x] 2.3 Cover the durable-token model: no refresh fields by default,
  `expires_at` computed only from a reported `expires_in` with injected
  `now`, token type and scope passthrough.
- [x] 2.4 Cover the session exchange: GET with Bearer and editor headers,
  epoch-to-naive-UTC `expires_at`, optional `refresh_in`, `endpoints.api`
  extraction, missing/invalid field rejection, empty-token fast failure,
  oversized-body rejection, and no echo of GitHub API `message` text.
- [x] 2.5 Cover the egress guard, transport-failure mapping (direct and
  routed) with secret-free messages and logs, routed GET/POST calls, and the
  owned-client close behavior.

## 3. Verification

- [x] 3.1 Run Ruff check/format, `ty check`, the new unit suite, and strict
  OpenSpec validation for the change and the specs tree.
