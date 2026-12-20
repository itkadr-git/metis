## Context

The Grok change (`automate-grok-account-sign-in`) established the local
autologin pattern: provider-aware records, an `AttemptWorker` builder with
three callbacks, a pure screen classifier + state machine, a browser driver
over `BrowserAutomation`, and an onboarding service that persists durable
tokens through the encrypted provider path. This change applies the same
pattern to Cursor, whose supported sign-in differs structurally from both
the OpenAI device flow and the xAI device flow.

## The confirmed sign-in flow

The IDE/API-key paths cannot serve automated onboarding: the IDE's own PKCE
authorization-code flow releases the code through a `cursor://` deep link
(no interception seam in a plain browser), and the OAuth-applications flow
is partner-gated with a separately registered client. The supported path is
the CLI login handshake used by the public CLI clients (oh-my-pi and its
senpi port, `packages/ai/src/auth/oauth/cursor.ts`):

1. generate a PKCE S256 pair and a request uuid;
2. open `https://cursor.com/loginDeepControl?challenge=...&uuid=...&mode=login&redirectTarget=cli`
   in a browser and complete the email/password sign-in (plus 2FA or email
   verification) there;
3. poll `GET https://api2.cursor.sh/auth/poll?uuid=...&verifier=...`:
   `404` = not approved yet, `429` = slow down, `200` releases
   `{accessToken, refreshToken, ...}`, while `400/401/403/410` are definitive
   rejections;
4. renew the session with the existing documented refresh grant
   (`POST https://api2.cursor.sh/oauth/token`, `grant_type=refresh_token`),
   using the established public Cursor application id already used by
   `refresh_ide_token`.

Because the release is poll-based, no login-browser change is needed: the
browser talks only to `cursor.com`, the confirmed `accounts.spacexsi.com`
sign-in host, its transitional `accounts.x.ai` counterpart, and the legacy
`authenticator.cursor.sh` fallback. The PKCE verifier never
enters any URL the browser sees, and the poll runs server-side through the
same bounded-transport discipline as every other Cursor call.

## Live-risk register

- **Poll response shape**: field names `accessToken`/`refreshToken`/`idToken`
  come from the public CLI implementations; upstream does not formally
  document the endpoint. Any deviation fails as a fixed `invalid_response`
  client error -- nothing unproven is stored, and the operator reruns.
- **Refresh client id**: public clients differ historically, so the
  implementation keeps the existing measured public Cursor application id
  (`CURSOR_OAUTH_CLIENT_ID`) rather than inventing a separate `cli` identity.
  The refresh path remains unwired for serving in this change and must pass a
  live refresh check before that wiring ships.
- **DPoP-bound refresh tokens**: newer CLI logins may release
  `session_rt_...` refresh tokens that renew only with the issuing client's
  DPoP signer; a plain refresh grant then fails permanently. Stored tokens
  still serve; renewal needs re-login. The serving-side refresh wiring must
  map that failure to `reauth_required`, not retry.
- **Observed DOM and remaining drift**: a credential-free live probe confirmed
  the deep-control cookie banner, `Continue to sign in`, the redirect to
  `accounts.spacexsi.com`, and its exact `Login with email` method. The driver
  covers those screens. Later CAPTCHA, SSO, account-choice, or new verification
  screens still degrade to owner help instead of typing anywhere.

## Decisions

- **Provider metadata over comparisons**: the optional-2FA import format is
  driven by the existing `require_totp` parser argument (true only for OpenAI);
  store/import/supervisor keep their small per-provider tables, mirroring
  the Grok change's shape.
- **Egress discipline**: the login poll and usage proof run with the
  direct-egress opt-in like the Grok flow; the poll URL carries the PKCE
  verifier, so it is never logged (transport failures map to fixed
  credential-free messages before any logging).
- **No REST surface**: `CursorSignInOnboardingService` is worker-facing
  only; a dashboard REST flow would duplicate the autologin console for no
  operator need today.
- **Account key = provider subject**: the session JWT `sub` keys the row,
  keeping the store's duplicate-subject refusal strict across the API-key
  and sign-in paths; the usage proof gates persistence.
