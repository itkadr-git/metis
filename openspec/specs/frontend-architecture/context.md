# Context: frontend-architecture

Normative requirements live in [`spec.md`](./spec.md). This document covers
dashboard localization and the progressive-disclosure navigation and settings model.

## Metis version in the footer

See [the update indicator](spec.md#requirement-footer-version-update-indicator). The running package supplies the version through the protected API; the built dashboard uses its package version if the request fails. An old response pointing to the upstream project's release page can otherwise send an operator to a different product. For example, a Metis RC with no published stable update shows its current version alone.

## Japanese dashboard locale

### Purpose and scope

Japanese extends the existing runtime locale mechanism to the entire translated
dashboard surface. Requirements live in [spec.md](./spec.md). English remains the
fallback. Backend messages, account names, model identifiers, and other external
content retain their original values.

### Decisions and constraints

The flat `ja.json` bundle uses the same keys and interpolation variables as
English, including plural variants for future key parity checks. All language
menus display the native name `日本語`. The existing `codex-lb-language` storage
key and query parameter → saved preference → browser detection order are reused;
there is no new server setting or dependency.

Japanese dates use `ja-JP` through the shared Intl formatters. The API-key expiry
picker uses the installed DayPicker Japanese locale, including its accessible
labels. Explicit ISO and time-format preferences, expiry serialization, timezone
selection, compact `K/M/B` quantities, and USD `$` formatting are preserved.
API-key limit summaries and details reuse the limit editor's translated period labels so
daily, weekly, and monthly windows also follow the active language.
Reports generation timestamps also use the shared formatter, including when the
browser language differs from the selected dashboard language. The Reports page
subscribes to date display preference changes so switching to ISO updates the
visible timestamp immediately.
The API-key edit dialog reuses the translated limit type, window, and all-model
labels for current usage; for example, a weekly token limit without a model
filter displays `トークン (週次, すべてのモデル)`. Model identifiers and
numeric/currency formatting remain unchanged.

Company sign-in uses the established `社内認証` terminology. The OIDC wizard,
provider confirmation, pending-account screen, and account rename dialog share
the same Japanese bundle. Provider names, claim names, redirect URLs, and the
reference an administrator uses to locate a sign-in retain their original values.

The automatic account management card uses `認証情報` consistently for SCIM
credentials. Its Japanese copy explains the company sign-in prerequisite,
email matching that avoids duplicate accounts, and the one-time display of a
new credential. Administrator-provided labels and last-received values remain
interpolated; for example, a credential named `Company directory` is described
as `「Company directory」の認証情報です。`.

### Example and failure modes

A first-time visitor using `ja-JP` sees the dashboard in Japanese. Choosing
English in either language menu takes effect immediately and persists on reload.
Opening `/settings?lang=ja` overrides that saved preference and stores Japanese.
An unsupported language resolves to English. If browser storage is unavailable,
the existing language detector can still use the URL or browser language, but
cannot retain a manual selection across reloads.

Provider recognition does not imply that a dashboard account exists: the
Japanese pending-account screen asks the user to contact an administrator and
preserves the sign-in reference. The connection test copy also distinguishes
successful testing from enabling company sign-in; the test grant is valid for
ten minutes and is consumed when sign-in is enabled.

### Verification

Locale tests compare all supported bundles' keys and Japanese interpolation and
markup against English. Formatter and expiry-picker tests cover Japanese dates,
relative times, operational units, and date selection. Browser regressions in
`frontend/screenshots/capture.spec.ts` exercise real routes with fixture APIs,
desktop/mobile menus, reload persistence, login copy, and validation markup.
The bundle comparison also catches obsolete keys when main removes a feature.
After synchronizing main, compare against the merged English bundle and rerun
the frontend suite so both additions and removals are covered.

## Progressive disclosure (nav + settings)

### Purpose

Part of the simplicity effort (PRINCIPLES.md P3, progressive disclosure): keep
the first-run dashboard surface small — import accounts, hand out an API key,
point a client at the proxy — while every power feature stays one explicit
interaction away.

### Decisions

- **Core vs Advanced split.** Nav: Dashboard, Reports, Accounts, APIs,
  Settings are core; Automations (scheduled warm-up jobs) is the only advanced
  destination today. Settings: Appearance, Import, Guest Access, Password,
  Session, TOTP, and API Keys stay flat; Routing tuning, Upstream Proxy pools,
  Model Sources, Firewall, Quota Planner, and Sticky Sessions collapse into
  the Advanced group.
- **One-item Advanced menu is intentional, not over-engineering.** The menu is
  the mandated landing zone for future power features per PRINCIPLES.md P3: a
  new page-level destination defaults to the Advanced menu unless a spec
  explicitly designates it core.
- **Advanced sections fetch on expand, not on page load — intentional.** The
  Advanced settings group unmounts its children while collapsed (Radix
  Collapsible default, no `forceMount`). Sections that issue queries on mount
  (firewall entries, quota planner, sticky sessions, model sources) therefore
  do not fire network requests when an operator merely opens `/settings`; the
  requests fire on the first expand. This trims first-paint work for the
  common path and must not be flagged as a data-loading regression.
- **One route list.** `layout/nav-items.ts` defines `CORE_NAV_ITEMS` and
  `ADVANCED_NAV_ITEMS` for desktop, mobile, the route guard and the core-nav
  simplicity budget. A session without `accounts:read` does not subscribe to
  account list updates for a badge.
- **Layout belongs to the browser.** `metis-navigation` stores `sidebar`,
  `rail` or `top`. Unknown values and unavailable storage start with the
  sidebar. The drawer below 64rem is temporary. Changing modes leaves the
  routed page mounted; the skip link focuses its main landmark directly so
  settings deep links keep their fragment.
- **Russian operators.** `ru` and regional Russian preferences use the same
  `codex-lb-language` setting as other locales. Displayed durations use the
  translated unit; API timeframe values remain `1d`, `7d`, `30d`. The Russian
  catalog tests compare all English keys, numbered slots and interpolation
  variables, including `one`, `few`, `many` and `other` forms.
- **No new routes.** `/automations` deep links stay as-is. The legacy
  `/firewall` compatibility route redirects to `/settings?advanced=1#firewall`
  so Advanced expands and the firewall section is in view; plain `/settings`
  stays collapsed by default. Regression tests cover both.

### Example

A read-only guest opens `/settings`: they see Appearance, Import, and API Keys
cards plus a collapsed "Advanced settings" row. No firewall/quota/sticky-session
requests have been issued. One click on the row mounts all six advanced
sections with their controls disabled by the existing `canWrite` gating.

### Testing notes

- Tests that asserted advanced sections on load (settings-page unit test,
  firewall integration flow, header Automations link) expand/open first —
  asserting through the same one-interaction path an operator uses.
- The accounts reset-credits badge stays on the core Accounts item in both
  desktop and mobile navs.

## Dashboard partial-failure isolation

### Purpose and scope

The dashboard overview and request-log listing are independent operator surfaces. A request-log storage or listing outage should not remove healthy fleet quota and account controls. Normative behavior lives in [`spec.md`](./spec.md); while the change is active, its added requirement lives in [`../../changes/preserve-dashboard-overview-on-log-failure/specs/frontend-architecture/spec.md`](../../changes/preserve-dashboard-overview-on-log-failure/specs/frontend-architecture/spec.md).

### Decision rationale

The page composes overview-backed view data as soon as overview data exists and treats request logs as a section-local state machine: initial loading, terminal error announced through a local alert semantic, or ready. Recovery calls the existing request-log query's local refetch operation. A broader dashboard invalidation was rejected because it would refetch healthy data and could make usable incident context disappear.

### Constraints and non-goals

This boundary does not change API shapes, query keys, retry policy, polling, or backend reliability. It does not preserve stale rows after later refetch failures, introduce route splitting or global state, or define global live-region behavior. The header refresh action intentionally keeps its existing broad refresh semantics; only the Request Logs Retry action is local.

### Failure mode and example

If overview, projections, and request-log options return successfully while the initial listing reaches terminal HTTP 500, operators continue to see statistics, quota charts, and account controls. The Request Logs heading remains visible with a locally announced endpoint error and native Retry control. After the endpoint recovers, keyboard-activating Retry replaces that error with the returned rows without issuing another overview request.

### Testing notes

The product-boundary regression renders the real `/dashboard` App route with the production query retry policy and MSW handlers. It counts each request family, seeds unique values for a statistic, quota surface, projection metric, and account control, focuses and keyboard-activates native Retry, holds the recovered listing response pending long enough to assert all healthy surfaces remain mounted, and then verifies the recovered row.

## Import multiple auth files

Sequential imports reuse the existing single-file request and refresh hook. A batch of A, B, C that fails on B retains B and C for retry and never resubmits A. Selection and submission are disabled while a request is in flight. The API and OAuth flows remain unchanged.

## Source assignment review

The key editor uses [conditional assignments](../api-keys/spec.md) when changing sources. Selecting the first source on an unrestricted key narrows access to the selected set. Removing the last one and explicitly accepting the change lifts the restriction for sources that allow implicit access. Cursor and managed Grok require explicit assignment, even with all models allowed. When the saved policy has changed since the draft was opened, review the latest assignments before deciding again.

The edit form uses one scrolling body for both columns. On compact screens the columns stack; independent height limits would add up to more than the viewport. The header and action bar stay outside the scroll region, including when a policy conflict replaces the editable fields.

## Cursor setup feedback

See [the dashboard contract](spec.md) and [account setup](../account-providers/spec.md). After browser approval or personal-key entry, the result and the stored row use the same setup facts. For example, a paused owner can have a successful inventory timestamp and no available models. The assignment step belongs to the key editor; discovery does not issue a test request. Refreshing affected queries keeps the forms and account list aligned after a reconnect or state change. The account row and request details identify the same opaque reference by provider. Copying that reference into request search locates the owner's traffic without displaying their email in history.

## Codex pool availability

The [overview header](spec.md#requirement-dashboard-accounts-section-shows-account-availability-summary) and the pool card use a single snapshot. A quota badge describes current usage; it cannot establish that an account needs sign-in or that its session has stopped working. With 184 active accounts and 11 still eligible among 14 awaiting sign-in, 195 of 224 are eligible and 29 are unavailable. Three of those 29 need sign-in. Historical sign-in alerts cross these categories and are counted separately.

The [live groups](spec.md#requirement-operators-can-inspect-current-codex-eligibility-groups) use `/accounts?provider=codex&availability=…` for `total`, `active`, `routable`, `unavailable`, `reauthRoutable` and `reauthUnavailable`. The account list reuses the access expiry already decoded for the authorized operator. An old server without per-row decisions cannot distinguish usable warnings from blocked ones. Switching to a provider or an issue group removes this filter. The account list refreshes independently of the overview, so its counts can reflect newer changes.

## Pool recovery actions

The [sign-in notice](spec.md#requirement-pool-attention-explains-unavailable-automatic-sign-in-data) describes an external connector, a local read failure or incomplete details. Earlier snapshots sometimes filled in zeros without measuring. A stopped-reasons map (even an empty map) or a positive recovery or console total is evidence of an earlier measurement. The four counts must still add up: if 18 accounts need sign-in and the breakdown totals 17, the card keeps 18 and points to the console. Valid console totals can still be viewed independently. Snapshot delay uses the existing page notice.

The pool attention card derives ChatGPT readiness, pending, stopped and missing-credential counts from the same planner snapshots used by automatic reauthentication. A Grok account counts once when the stored lifecycle requires reauthentication, or an active account has an expired grant or a catalog rejection at or after its last refresh. Current automatic exchanges and deferred retries appear in separate [progress filters](../account-providers/spec.md#requirement-current-provider-issues-open-the-matching-account-records) instead. For example, an exchange waiting after a 429 contributes one retry and zero manual sign-ins. Earlier rejections concern the previous grant. The list applies the same precedence in the setup view. The dashboard snapshot and the live inventory can be read at different times: a link filters the current rows, so a resolved incident can open an empty group. Counts contain no identities or provider error bodies. The accounts link opens the normal account list; the automatic sign-in link opens the existing Accounts dialog with `?autologin=1`. Every shipped locale carries the new labels and actions.
