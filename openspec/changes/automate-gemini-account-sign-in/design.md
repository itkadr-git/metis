## Context

The Cursor change (`automate-cursor-account-sign-in`) established the
credential-provider autologin pattern: provider-aware records, an
`AttemptWorker` builder with three callbacks, a pure screen classifier + state
machine, a browser driver over `BrowserAutomation`, and an onboarding service
that persists durable tokens through the encrypted provider path. Gemini
differs structurally: Google's authorization-code flow releases the code
through the manual `codeassist.google.com/authcode` page, not through a
poll-based release, so the browser -- not a server poll -- observes the code.

## The confirmed flow

Everything below reuses existing, proven building blocks:

1. `app/core/clients/google_oauth.py` already implements the Gemini CLI PKCE
   flow: `generate_pkce_pair` / `generate_state` /
   `build_authorization_url` (manual `codeassist.google.com/authcode`
   redirect, offline access), `exchange_google_authorization_code`,
   `refresh_google_tokens` and `fetch_google_user_identity`, all with fixed
   credential-safe error strings. The client stays unchanged.
2. The browser walks the real authorization URL on `accounts.google.com`
   (email, password, 2FA, consent) and lands on
   `codeassist.google.com/authcode`, which displays the authorization code.
3. The login-browser agent's existing `POST /find` endpoint returns the first
   match of a caller-supplied regular expression over the page address, the
   visible text and the non-password field values (`rb.py`,
   connectors/chatgpt-pool). The Antigravity connector has read Google
   authorization codes this way in production with the pattern
   `\b4/[0-9A-Za-z_-]{20,}` -- the same Google code family this flow lands on.
4. The server side exchanges the code once (PKCE verifier from the flow
   store), requires the refresh token, reads the Google subject from the
   existing userinfo endpoint, and persists through
   `ProviderAccountOnboardingService` (GEMINI declares
   `refresh_required=True`).

## In-memory completion (not a device flow)

The attempt worker's `DeviceOAuth` protocol is duck-typed, so the Gemini
adapter reuses it without generalizing it: `start` opens the flow and
publishes the authorization URL to the attempt state; `poll` runs a bounded
wait loop. The completion seam is attempt-local and in-memory: the driver
hands the found code to the adapter (`submit_code`), and the poll loop --
the only database-touching task of the attempt -- performs exactly one
`complete_flow` call. No separate orchestration exists, no loopback server is
opened, and the code value lives only in the driver's memory and the adapter
handoff until the service consumes it inside the exchange call. Cancellation
of the poll loop therefore cancels the exchange, and the no-late-success
check stays in both the adapter and the worker.

## Live-risk register

- **`/find` over-matching**: the endpoint also scans field values, so the
  client seam validates the returned match against the strict
  authorization-code shape (`4/` + at least 20 URL-safe characters, one
  bounded value) and treats anything else as a browser error that retries
  until the flow budget expires. The match is never logged, heartbeated, or
  stored.
- **Observed Google screen and remaining drift**: a credential-free live probe
  confirmed `accounts.google.com/v3/signin/identifier`, the text input
  `identifierId` with `Email or phone`, and the Next button. Google leaves
  `busy=true` on this visible form, so only loading or unknown screens wait on
  that flag; a recognized interactive form remains actionable. The classifier
  covers that form. Later password/TOTP/consent screens use stable form facts;
  phone verification, SSO hosts, and unusual challenges degrade to owner help.
  SSO-hosted domains stay unreachable by the allowlist on purpose.
- **Consent wording drift**: the consent page is clicked only through a
  narrow confirmed-button set on a recognized consent screen; anything else
  is owner help.
- **Missing refresh token**: with `access_type=offline` Google returns a
  refresh token on consent; a response without one is a terminal fixed
  failure that writes nothing (same atomicity contract as the Cursor usage
  proof).

## Decisions

- **Account key = Google subject**: the userinfo `id` keys the provider row,
  keeping duplicate-identity refusal strict; a rerun that signs in the same
  Google account updates the one row in place.
- **Hosts**: exactly `accounts.google.com` + `codeassist.google.com`. The
  token and userinfo endpoints are server-side calls and stay outside the
  browser allowlist.
- **No REST surface**: `GeminiSignInOnboardingService` is worker-facing only,
  like the Cursor sign-in service.
- **Egress discipline**: the exchange and userinfo calls run with the
  direct-egress opt-in like the Cursor sign-in service; the Google client
  already maps transport failures to fixed credential-safe strings.
