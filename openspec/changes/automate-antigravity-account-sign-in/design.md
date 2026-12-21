## Context

The Gemini change (`automate-gemini-account-sign-in`) established the Google
sign-in pattern: provider-aware records, an `AttemptWorker` builder with three
callbacks, a pure screen classifier + state machine, a browser driver over
`BrowserAutomation`, and an onboarding service that persists durable tokens
through the encrypted provider path. Antigravity differs structurally in one
point: Google releases the authorization code through the loopback redirect
(`http://localhost:51121/oauth-callback?code=...&state=...`) that the pinned
Antigravity client identity declares -- not through the manual
`codeassist.google.com/authcode` page -- and the redirect carries the OAuth
``state`` that must be verified before the exchange.

## The confirmed flow

Everything reuses existing, proven building blocks:

1. `app/core/clients/antigravity.py` already implements the Antigravity PKCE
   flow over Google's endpoints: `generate_pkce_pair` / `generate_state` /
   `build_authorization_url` (loopback `http://localhost:51121/oauth-callback`
   redirect, `offline access`, `prompt=consent`, the six-scope set),
   `exchange_authorization_code`, `refresh_tokens`, plus the Cloud Code
   eligibility stack. Its client id/secret pair is distinct from the Gemini
   CLI pair by construction; the sign-in service references only the client's
   module-level entry points, so the two providers can never silently share
   credentials.
2. The browser walks the real authorization URL on `accounts.google.com`
   (email, password, 2FA, consent) and Google then redirects the browser to
   the loopback callback. No local server is bound: Chromium replaces the
   failed page address with `chrome-error://`, but `Page.getNavigationHistory`
   retains the original attempted URL with its query.
3. The login-browser agent's `POST /find_history` endpoint matches one bounded
   regular expression over those history URLs, newest first. The
   `find_oauth_callback()` seam sends one repository-fixed pattern derived
   from the Antigravity client's own `callback_redirect_uri()` and accepts a
   match only when it parses back into exactly that scheme/host/port/path
   with one `code` and one `state` fitting the strict shapes. The match is
   never logged.
4. The service compares the handed state against the flow's own state under
   the flow lock, before the code-shape gate spends anything on an exchange
   (constant-time comparison); any mismatch turns the flow terminal with a
   fixed safe message and writes nothing.
5. The exchange, refresh-token requirement, userinfo identity proof and
   encrypted subject-keyed persistence run through the parameterized Google
   sign-in service (`gemini_auth`), with the Antigravity exchange entry point
   and message table supplied by the subclass.

## Seam discipline (no parallel product)

The Gemini service, classifier and driver keep their behavior byte-for-byte;
each gains one narrow seam:

- `gemini_screens.classify(..., code_page=...)` and `GeminiFlow.__init__`
  accept the provider's completion-page predicate (default: the manual
  authcode page, hoisted above the Google-host gate -- behaviorally
  identical for Gemini because that page is a Google host);
- `GeminiSignInDriver._make_flow(...)` builds the per-attempt state machine,
  and the antigravity driver overrides only the completion step
  (`_submit_auth_code`) to read the loopback callback;
- `GeminiSignInOnboardingService` resolves the provider key, the
  authorization-URL builder, the code shape, the exchange entry point, the
  exchange-error mapping and the fixed message table through overridable
  methods, plus an optional callback-state gate that Gemini leaves off (its
  code page carries no state).

The antigravity modules are thin: a classifier wrapper, a driver subclass,
a worker adapter mirroring the per-provider pattern, and the service
subclass. The worker adapter reuses `AttemptWorker` unchanged (ownership,
cancellation, no-late-success), and the completion seam stays the
attempt-local in-memory slot the driver writes and the poll loop drains.

## Live-risk register

- **Loopback address visibility**: a credential-free Chromium probe confirmed
  that the visible page becomes `chrome-error://chromewebdata/` while
  `Page.getNavigationHistory` retains the original callback with code and
  state. The classifier accepts the callback transition and the readback uses
  history rather than the visible error page. No local port or host script is
  introduced.
- **Finder over-matching**: every returned history match is re-parsed strictly
  (scheme, host, port, path, one code, one state, bounded length) and anything
  else is a browser error that retries until the flow's grace period turns it
  into owner help.
- **Foreign or replayed callback**: the state equality gate fails a callback
  from another flow, another provider, or a replay with a swapped state
  before the exchange; the code shape gate fails malformed codes. Both
  write nothing.
- **Missing refresh token**: `access_type=offline` + `prompt=consent` yields
  a durable refresh token; a response without one is the terminal
  `missing_refresh` failure that writes nothing (the Antigravity descriptor
  declares `refresh_required=True`).
- **Consent and unknown screens**: same narrow confirmed-control discipline
  as the Gemini driver; anything undecidable degrades to owner help.

## Decisions

- **Account key = Google subject**: the userinfo `id` keys the provider row
  under the ``antigravity`` provider key; duplicate-identity refusal stays
  strict per provider, so a Gemini row and an Antigravity row for the same
  Google account stay two independent records (the declared descriptor
  split).
- **Browser hosts**: exactly `accounts.google.com` -- the only host the
  driver itself navigates. The loopback callback is reached by Google's own
  redirect (no driver `goto`), and adding ``localhost`` to the allowlist
  would let a driver `goto` reach the container's own agent endpoint; the
  token, userinfo and Cloud Code endpoints stay server-side calls.
- **No REST surface**: the service is worker-facing only; activation and
  promo stay the existing separate services and endpoints, addressable by
  the persisted (provider, account key) identity.
- **Egress discipline**: the exchange and userinfo calls run with the
  direct-egress opt-in like the Gemini sign-in service.
- **No automatic activation**: sign-in never runs `loadCodeAssist`,
  `onboardUser` or promo workflows; those remain operator-invoked on the
  stored account.
