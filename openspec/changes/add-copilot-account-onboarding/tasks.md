## 1. Workflow

- [x] 1.1 Add `CopilotDeviceFlowStore`: process-local, in-memory, separate
  from the OpenAI OAuth flow state and the Grok device-flow store; bounded by
  pending cap, store cap, terminal retention, lazy expiry, and oldest-first
  pruning; the device code excluded from `repr` and dropped on terminal.
- [x] 1.2 Add `CopilotDeviceOnboardingService`: fail-fast blank account-key
  check, one `request_github_device_code` call per start, one
  `poll_github_device_token` call per poll with RFC 8628 `slow_down` interval
  widening and retryable transport failures, then the Copilot session
  exchange as proof of access and persistence through
  `ProviderAccountOnboardingService` with the durable GitHub token as
  `access_token`, `refresh_token=None`, and `identity_subject=None` under the
  operator-supplied account key.
- [x] 1.3 Confine the Copilot session token to the proof call: never stored
  on the flow record, the store, a response schema, a log line, or an audit
  detail; keep only the expiry instant and refresh hint as safe metadata.

## 2. HTTP surface

- [x] 2.1 Add `POST /api/provider-accounts/copilot/auth/start`,
  `POST /api/provider-accounts/copilot/auth/poll`, and
  `GET /api/provider-accounts/copilot/auth/status` behind the dashboard
  session, admin access, write access, and preset admin; map client failures
  to the safe upstream envelope, unknown flows to `copilot_flow_not_found`,
  the pending cap to `copilot_flow_limit_reached`, and refusals through the
  existing mapping.
- [x] 2.2 Add the request/response schemas: `accountKey` in at start,
  `flowId` in at poll/status; offer, pending hint, fixed safe terminals, the
  stored account view with lifecycle facts, and session expiry/refresh
  metadata out; no credential field on any response schema.
- [x] 2.3 Write one `copilot_provider_account_onboarded` audit event per
  completed onboarding with provider/account-key/created/previous-state
  details only.

## 3. Tests

- [x] 3.1 Integration over the real routes and database with fake
  GitHub/Copilot clients: start offer without the device code, pending and
  slow-down interval widening, success persistence (durable token
  ciphertext, NULL refresh, absent identity subject, operator account key),
  session metadata on the success answer, proof-failure atomicity, terminal
  safety and idempotence, retryable transport failure, unknown/blank ids,
  bounded store (pending cap, lazy expiry, pruning), concurrency sharing one
  provider exchange, admin/write gates, and leakage assertions over bodies,
  logs, ciphertext columns, and audit rows.
- [x] 3.2 Prove that a pending session proof for one flow does not hold the
  shared store lock or prevent a different flow's GitHub poll and completion.

## 4. Verification

- [x] 4.1 Run the focused integration suite against an isolated throwaway
  database; ruff check/format; `ty check`.
- [x] 4.2 Validate the change in OpenSpec strict mode.

## 5. Dashboard UI

- [x] 5.1 Add the Copilot device schemas and the api-client functions for
  `POST /api/provider-accounts/copilot/auth/start` and `.../poll`; no token
  input renders on the Copilot branch.
- [x] 5.2 Add `useCopilotDeviceAuth`: explicit start under the account key,
  interval-driven polling honoring `slow_down`, retryable transport
  pendings, safe terminals, success with the account/session metadata plus
  list invalidation, and timer cancellation with late-answer drops on close,
  provider switch, or unmount.
- [x] 5.3 Wire the device-flow pane into the add-provider dialog with the
  safe external verification link, user code, countdown, and session
  metadata on success; keep the generic and Cursor paths unchanged and the
  read/write gates intact.
- [x] 5.4 Translate the new strings across en, ru, ja, ko, zh-CN and keep
  locale key parity.
- [x] 5.5 Focused MSW regressions through `ProviderAccountsSection`: start,
  slow_down, retryable pending, success and list refresh, denial/expiry/error
  and start refusal, close/unmount cancellation, provider switching.
- [x] 5.6 Frontend typecheck, lint, focused suites with
  `NODE_ENV=development`, a production build into a temporary outDir, and
  strict OpenSpec validation of the change and the canonical
  `account-providers` spec.
