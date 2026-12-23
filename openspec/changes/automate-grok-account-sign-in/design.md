## Context

The xAI device-onboarding service (`app/modules/account_providers/grok_auth.py`)
already owns the RFC 8628 device flow for Grok: `start_flow` opens one bounded
xAI device authorization and returns the operator-facing facts (verification
URL, user code, cadence), and `poll_flow` runs ONE bounded token poll per call,
persisting the durable access/refresh/id tokens once through the existing
encrypted `ProviderAccountOnboardingService` keyed by the provider subject. The
local autologin stack (`app/modules/autologin/local/`) already provides the
supervised login browser, the attempt worker with ownership/cancellation and
no-late-success checks, the owner inbox, and the ChatGPT sign-in driver.

The GitHub Copilot change (`automate-copilot-account-sign-in`) established the
provider-worker pattern: attempt worker reuse, a provider-local driver over the
same `BrowserAutomation` protocol, a secret-free summary, and additive store
seams. This change applies the same pattern to Grok and completes the wiring
the Copilot change deliberately left out (supervisor dispatch and per-attempt
browser hosts).

## Goals

- One-shot operator experience: store credentials once, run the internal
  autologin, get a working Grok provider account -- no manual user-code
  transfer.
- Zero parallel product: ownership, cancellation, single-active rule, queue
  gates, and persistence stay in the existing machinery; the new code supplies
  callbacks and additive seams only.
- Credential discipline: no password, TOTP value, device code, or token ever
  reaches logs, autologin state, or the onboarding marker beyond the already
  permitted device user code and verification URL.

## Decisions

### Rerun behavior: keep the service's subject keying (no service change)

`GrokDeviceOnboardingService` keys the provider account by the provider
subject and refuses a duplicate identity claimed under a different account
key. That contract stays untouched. Consequences, by design:

- A rerun of the same autologin record with the same xAI identity onboards
  under the same (provider, account key) pair; the existing onboarding path
  is idempotent per pair, so the row is updated in place (`created=False`)
  with fresh tokens. No duplicate refusal can fire, because the account key
  IS the subject.
- A rerun that signs in a different xAI account lands on its own subject-keyed
  row and the marker is updated to the new link; no record is overwritten.
- Unlike the Copilot change, no stable `local-autologin-{n}` key is derived:
  using a fixed key here would fight the subject-keyed duplicate protection
  instead of riding it.

### Recognition: stable form facts plus the observed xAI flow

The xAI sign-in is recognized by input types and attributes (email/password/
`one-time-code`), xAI hosts, the attempt's verification-URL path, authorize-
like consent buttons, and success text. A credential-free live probe confirmed
`accounts.x.ai/oauth2/device`, its cookie banner, the `Login with email`
method screen, the email/Next step, and the combined email/password/Login form.
The driver explicitly handles those transitions. Anything else is `unknown`
and degrades to owner help after a grace period. Wrong-password phrases are a
small conservative set and trigger a terminal halt (`bad_password`,
permanent) so the account is never lockout-looped. TOTP: stored secret with
fresh-window timing and at most one retry (`bad_totp` terminal); without a
secret the existing owner SMS-code inbox answers. The device user code is
refused terminally on a rendered rejection (`device_rejected`) -- the code is
attempt-local, so a rejection means expiry, not a typo to retry.

### The stable onboarding link

The driver navigates to the flow's actual `verification_url`, captured once
when the adapter publishes it to the attempt state, and re-reads that one link
for the whole attempt. An attempt whose state lost the link fails fast
(`flow_lost`) instead of navigating anywhere else. The link and the user code
are the only flow facts published to the attempt state -- the same facts the
dashboard already renders.

### Per-attempt navigation allowlist

`BrowserAgentClient` gains `allowed_hosts` (default: the OpenAI sign-in pair
`openai.com`/`chatgpt.com`), validated at construction (lower-case, no path,
no spaces). `ChromiumBrowserFactory.start` threads the same keyword through.
The supervisor computes the hosts per record from the store's provider key:
`grok` widens to `accounts.x.ai` + `auth.x.ai` (the device verification page
and the xAI sign-in hosts); `github_copilot` uses `github.com` only, and `openai` keeps the
built-in default. There is deliberately no allow-anything mode. The launcher
passes the same comma-separated set as `RB_ALLOWED_HOSTS` to the login-browser
container, whose existing agent enforces it alongside `RB_ALLOW_ANY=0`.

### Supervisor dispatch

`get_local_autologin_supervisor` builds its worker per attempt:
`store.account_provider(n) == "grok"` runs `build_local_grok_attempt_worker`;
`github_copilot` runs the Copilot builder; `openai` runs the existing ChatGPT builder.
Custom `worker_factory` injections (tests) are unaffected.

### Import with a provider

`AutologinImportRequest` gains `provider` (default ``openai``, pattern-
restricted to the known set). The local client forwards it; the importer
creates new records with that provider and, when a matched record already
exists under a different provider, rejects the batch before mutation with an explicit line-numbered conflict and
leaves existing records untouched. The Grok text format allows the optional 2FA
secret to be omitted (two-field lines, custom separators without a secret
part); the OpenAI format still requires the secret, byte-for-byte unchanged.
A record's provider is never silently rewritten by an import or a credential
save.

## Risks / Trade-offs

- The xAI sign-in can add CAPTCHA, SSO, account-choice, or new two-factor
  screens after the confirmed flow; the classifier falls back to owner help,
  trading full automation on those screens for safety.
- The provider-account row of a Grok record is not deleted when the autologin
  record is purged; the marker keeps `provider` + `provider_account_key` for a
  follow-up deletion change.
- Migration of autologin records between backends always creates
  openai-default records; a Grok record migrated this way would need its
  provider set again at the target (recorded as a known limitation here, not
  a new seam in this change).
