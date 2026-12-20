## Internal backend boundary

The browser sign-in console keeps its current dashboard API and UI. A local backend implements that contract inside Metis; the remote connector remains available only until the local backend reaches live acceptance.

The local root is `<data_dir>/autologin`. A numeric registry owns stable account numbers. Credential JSON is encrypted as one authenticated payload with the existing `TokenEncryptor`; state, queue, and onboarding markers contain no credential values. Atomic replacement and a shared file lock protect file state between the dashboard process and worker processes.

Completed OAuth data is passed as bytes to `AccountsService.import_account`. This reuses Metis identity claims, workspace slots, Fernet token storage, proxy-related status rules, cache invalidation, and usage refresh instead of maintaining a second account importer. The local onboarding marker stores only state, account ID, timestamps, and a bounded error type.

Browser workers retain the existing one-account-at-a-time flow and Chromium agent protocol. Their lifecycle is ported separately so the production connector is not stopped before the internal flow passes offline and live acceptance. Docker/host access is confined to the browser lifecycle boundary and is never exposed through the dashboard API.

A shared-lock attempt registry assigns a random ID to each browser run and permits one active run across the local queue. Every heartbeat and terminal write must match that ID; stale workers lose ownership without changing a replacement run. The browser flow requires the same email, password, and TOTP fields as batch import.

The attempt worker owns the OAuth polling child, cancels and awaits it on every exit, checks ownership before importing tokens, and publishes terminal `done` only after Accounts accepts them. Accounts onboarding uses a fresh background session and rejects an OAuth identity whose email differs from the imported record before writing an account.

Device OAuth uses the lower-level OAuth client directly, outside the public singleton flow. Device auth IDs remain attempt-local memory; only the public code, verification URL, and expiry enter non-secret state. Token results are checked against attempt ownership and serialized to the nested AuthFile contract before Accounts onboarding. No child task or account write belongs to the OAuth helper.

One application-owned supervisor owns every worker task and browser handle. Its narrow browser interface supports start, readiness, screenshot, click, reload, back, wait, and close. Dashboard controls address only the current handle; cancel, delete, and application shutdown cancel and await the worker before releasing ownership. Native click coordinates are bounded to 1280×800.

The browser agent client holds a per-attempt bearer token only in memory, disables redirects and environment proxy inheritance, bounds JSON and JPEG reads, validates native image dimensions, and exposes only fixed errors. Reload fallback navigates only to the current HTTPS OpenAI/ChatGPT URL after the native reload endpoint is absent.

Screen recognition is pure: one typed snapshot produces one attempt-local Flow action, and the worker executes it once before taking a fresh snapshot. Cloudflare clicks require Cloudflare-specific evidence and use visible frame bounds or the fixed fallback point. Other CAPTCHA providers preserve the browser and request operator help without automatic clicks.

The async driver owns no independent process. It heartbeats the current attempt, resolves credentials only in attempt memory, and excludes operator waiting from its 15-minute work budget. Permanent credential failures set `halt`; twenty minutes of owner wait lead to `waiting_owner`, followed by `parked` after one further minute. Browser closure remains the supervisor's responsibility.

Connector and browser values are typed Settings fields with aliases for the existing `AUTOLOGIN_*` names. They require deployment-specific values rather than universal defaults: connector URL/credentials, image digest, network, and host volume root. The internal backend selector is a T4 rehearsal switch. The Settings budget moves from 97 to 104 in the same change for these explicit topology and rollout controls.

`AUTOLOGIN_BROWSER_IMAGE` and `AUTOLOGIN_BROWSER_NETWORK` together enable the real Chromium factory. The image must be pinned by digest, the Docker socket remains confined to the launcher, and no host port is published. `AUTOLOGIN_BROWSER_HOST_DATA_ROOT` maps the named-volume runtime path to the Docker daemon path. OAuth uses the existing route resolver and permits direct egress only for a routeless result.

The supervisor owns one serialized SMS autopilot loop when the internal backend starts. Its account port rechecks attempt identity and state before writing phone/code values into the encrypted inbox; the browser driver consumes them on its next iteration. Shutdown cancels and awaits this loop before closing attempts.

Manual phone, replacement, country, and SMS-code values use an encrypted one-shot inbox. The driver consumes them only for the matching visible step, confirms country and SMS channel before submission, and never overwrites a filled field. Terminal cleanup and account deletion erase the inbox.

`AUTOLOGIN_BACKEND=internal` is the server-only rehearsal switch. The internal adapter serves list, import, delete, SMS provider settings, cdkfast links, and durable operator commands. Browser actions return an explicit conflict when no browser worker is configured. SMS settings and phone-bearing attempts use authenticated encryption; links and commands contain no account credentials. Delete uses the request-scoped Accounts service so a completed onboarding marker removes the linked Metis account through the standard deletion path.
