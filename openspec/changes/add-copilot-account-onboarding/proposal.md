## Why

The GitHub Copilot auth client (`request_github_device_code`,
`poll_github_device_token`, `exchange_copilot_session_token`) exists in
isolation, and the `github_copilot` provider descriptor already declares the
optional refresh profile, but there is no operator way to land a Copilot
account into the provider account store. Operators need a dashboard surface
that runs the GitHub RFC 8628 device flow in bounded steps, proves the
durable token works through the Copilot session exchange, and persists the
account through the existing encrypted onboarding path.

## What Changes

- **New Copilot device-onboarding workflow**: a `CopilotDeviceOnboardingService`
  over a bounded, process-local flow store separate from the OpenAI OAuth
  flow state and the Grok device-flow store. `start` opens one GitHub device
  authorization under a stable operator-supplied account key; `poll`/`status`
  run ONE bounded GitHub token poll per call; `authorization_pending` and
  `slow_down` stay safe pending answers (interval widened 5s per `slow_down`),
  `access_denied`/`expired_token` turn safe terminals.
- **Proof gate before persistence**: once the device flow mints the durable
  GitHub user token, the flow exchanges the Copilot session token exactly
  once as proof of access; a failed proof turns the flow terminal `error`,
  writes nothing, and audits nothing.
- **Copilot credential profile**: only the durable GitHub token is stored --
  as the access credential with no refresh token (the descriptor's optional
  refresh profile) and no identity subject (the device flow yields no
  verifiable upstream subject, so none is invented). The Copilot session
  token is never stored, returned, or logged; only its expiry instant and
  refresh hint survive as safe metadata on the success answer. Upstream
  endpoints and any raw upstream payload have no field on any response.
- **Operator account key**: the account key is exactly the stable opaque
  identifier the operator supplied at start; it is never derived from the
  device code, the durable token, or the session metadata.
- **Dashboard routes**: `POST /api/provider-accounts/copilot/auth/start`,
  `POST /api/provider-accounts/copilot/auth/poll`, and
  `GET /api/provider-accounts/copilot/auth/status` behind the dashboard
  session, admin access, write access, and preset admin, answering the
  fixed safe envelopes; one `copilot_provider_account_onboarded` audit event
  per completed onboarding with identity/lifecycle details only.

- **Dashboard add-form Copilot path**: the existing provider account add
  dialog gains a GitHub Copilot branch that runs the device flow under the
  operator-supplied account key: an explicit start action, the verification
  URL as a safe external link, the user code with remaining lifetime,
  interval-driven polling that honors `slow_down`, retryable transport
  pendings, safe terminals with restart, a success view carrying the account
  result plus session expiry metadata, and timer cancellation on close,
  provider switch, or unmount. No token input renders for Copilot, the
  generic and Cursor paths stay unchanged, and all five locales are
  translated.

Not in this change: Copilot request serving (the shared-pool/deployment
conditions require a separate decision), token-refresh scheduling, routing or
account selection, and Cursor/Antigravity/Grok flows.

Depends on: `add-copilot-provider` (the isolated Copilot auth client) and
`add-optional-refresh-credential-profile` (the descriptor's optional refresh
profile). Neither is synced to the canonical spec yet; this change's deltas
stay independent and canonical main syncs all of them later.

## Capabilities

### New Capabilities

- (none)

### Modified Capabilities

- `copilot-auth`: a dashboard device-onboarding surface for GitHub Copilot
  accounts with a proof-of-access gate, durable-token-only persistence, and
  credential-free responses, logs, and audit.
- `account-providers`: the accounts-page add form runs the Copilot device
  flow safely, beside the generic token form and the Cursor path.

## Impact

- Code: new `app/modules/account_providers/copilot_auth.py` (flow store,
  service, router); schemas in `app/modules/account_providers/schemas.py`;
  router registration in `app/main.py`.
- Tests: route-level integration coverage over the real routes and database
  with fake GitHub/Copilot clients (leakage, concurrency, idempotence, access
  gates, bounded store).
- Dashboard UI: `frontend/src/features/provider-accounts/` -- Copilot device
  schemas, api-client functions, `useCopilotDeviceAuth`, the device-flow pane
  inside the add dialog, five locale files, and MSW regressions through
  `ProviderAccountsSection` (`provider-accounts-copilot-device.test.tsx`).
- OpenSpec: this change folder (including the dashboard UI delta); canonical
  `account-providers` spec updated alongside, canonical `copilot-auth` spec
  synced at archive time.
