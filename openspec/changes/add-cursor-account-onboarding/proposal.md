## Why

The Cursor auth/usage client (`exchange_user_api_key`,
`fetch_current_period_usage`) exists in isolation, but there is no operator
way to land a Cursor account into the provider account store: the exchange
client has no onboarding surface, and the store's typed credential profile
exactly fits Cursor's grant -- a user API key exchanged for a short-lived
access token with no refresh token. Operators need a dashboard write route
that exchanges once, proves the access token works, and persists the
account through the existing encrypted onboarding path.

## What Changes

- **New Cursor onboarding workflow**: a `CursorAccountOnboardingService`
  that exchanges the operator-supplied Cursor user API key exactly once,
  proves access by fetching the current-period usage with the exchanged
  access token, and only then persists the credentials through
  `ProviderAccountOnboardingService` with `refresh_token=None` (the Cursor
  descriptor declares the optional refresh profile) and no identity
  subject (the exchange yields no verifiable upstream subject, so none is
  invented).
- **Operator account key**: the account key is exactly the stable opaque
  identifier the operator supplied; it is never derived from the API key,
  the access token, or the usage data.
- **Safe usage exposure**: the fetched snapshot is projected onto numeric-
  safe facts only -- billing-cycle bounds, plan amounts and percents,
  spend-limit amounts, and the `enabled` flag. Upstream text
  (`displayMessage`, `limitType`) and any raw payload never reach a
  response.
- **Dashboard route**: `POST /api/provider-accounts/cursor/onboard` behind
  the dashboard session, admin access, and write access, answering the
  stored account view, lifecycle facts, and the safe usage view; one
  `cursor_provider_account_onboarded` audit event per completed onboarding
  with identity/lifecycle details only.
- **Dashboard add-form Cursor path**: the existing provider account add
  dialog narrows to the account key plus a write-only Cursor user API key
  when Cursor is selected, submits those two fields only to the Cursor
  onboarding route, clears the API key after success and on close, and
  renders the response's safe usage summary (cycle bounds, included and
  remaining amounts, total percent, enabled flag) without upstream text.
  Other providers keep the generic token form and the generic onboarding
  route unchanged, behind the same write gate, with all five locales
  translated.

Not in this change: Cursor request serving (deliberately unimplemented:
upstream account limits are a documented risk), token refresh scheduling,
and routing or account selection.

Depends on: `add-optional-refresh-credential-profile` (the descriptor's
optional refresh profile and the NULL-refresh store column). If that
change is not yet synced to the canonical spec, this change's deltas stay
independent and canonical main syncs both later.

## Capabilities

### New Capabilities

- (none)

### Modified Capabilities

- `account-providers`: a Cursor exchange-prove-persist onboarding route
  with numeric-safe usage exposure and credential-free responses, logs and
  audit.
- `subscription-release-scope`: Cursor account onboarding joins the released
  surface while Cursor serving and all other future provider-specific
  connectors remain excluded.

## Impact

- Code: new `app/modules/account_providers/cursor.py`; route and schemas
  in `app/modules/account_providers/api.py` / `schemas.py`.
- Tests: unit coverage of the service (exchange-once, proof gate, refresh
  profile, safe projection, failure atomicity) and route-level coverage of
  the HTTP surface (envelopes, permissions, leakage assertions).
- Dashboard UI: `frontend/src/features/provider-accounts/` -- onboard dialog
  (Cursor branch, safe usage summary), api/schema additions for the Cursor
  route, the onboard mutation, section wiring, five locale files, and
  focused dialog-path tests (`provider-accounts-cursor-onboard.test.tsx`).
- OpenSpec: this change folder (including the dashboard UI delta); canonical
  `account-providers` spec UI behavior updated alongside.
