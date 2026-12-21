## Context

The local autologin stack already owns the hard parts: a supervised Chromium
login browser (`launcher.py`) speaking the `BrowserAutomation` protocol
(`browser.py`, `driver.py`), encrypted per-record credentials, a single-active
attempt with heartbeat ownership (`store.py`), an owner inbox for values the
automation cannot decide, and an attempt worker whose callbacks separate the
device flow (`worker.py`). The Copilot side already owns the device flow:
`CopilotDeviceOnboardingService` opens the GitHub device authorization, runs
one bounded token poll per call, proves the durable token through the
Copilot session exchange exactly once, and persists only the durable GitHub
token through the idempotent onboarding path.

The change therefore adds no new flow logic on either side: it wires the two
with a provider-local adapter and adds a GitHub-specific browser driver.

## Goals

- One operator input moment: email/password (+ optional TOTP secret) on the
  autologin record; the worker performs GitHub sign-in and device
  authorization without any manual code transfer.
- Reuse attempt ownership, cancellation, bounded polling, proof-gated
  persistence, and the encrypted provider-account store unchanged.

## Non-goals

- Any new SMS backend: SMS and secretless TOTP go through the existing owner
  SMS-code inbox; an undecidable screen is safe owner help.
- Changes to ChatGPT/Grok/Cursor flows or route registration.

## Decisions

- **Reuse `AttemptWorker` as the orchestration spine.** The adapter
  (`LocalCopilotDeviceOAuthFlow`) satisfies the worker's device-flow callback
  shape: `start` opens one Copilot device flow under the record's stable
  account key and publishes the verification URL and user code to the attempt
  state (the same facts the dashboard already renders); `poll` drives one
  bounded `poll_flow` call per loop iteration until the flow turns terminal
  and returns a secret-free summary. The worker keeps the ownership checks and
  cancels the pending poll on failure or cancellation, so no late success can
  reach onboarding.
- **Session-per-poll.** The adapter opens one background session per
  `poll_flow` call through `open_copilot_onboarding_service`, mirroring the
  request-scoped context: no `AsyncSession` is shared across concurrent
  tasks, and no connection is held across the whole attempt.
- **Stable account key derived from the record.** `local-autologin-{n}` is a
  pure function of the record number, never of the device code, the token, or
  session metadata. Reruns land on the same provider row. The autologin
  onboarding marker records the link (`provider` +
  ``provider_account_key``) with additive optional keys; markers without them
  keep the legacy shape.
- **GitHub driver mirrors the ChatGPT driver's discipline** (heartbeat per
  loop, run budget, owner wait then park) with a `github.com`-specific pure
  classifier and flow. The combined login form fills identifier then password
  using the snapshot's filled flags; every text field degrades its focus to
  the form's first input because GitHub names the identifier field ``login``.
  Wrong credentials fail permanently on the first rendered error (no repeated
  lockout attempts), matching the store's halt semantics.
- **Navigation allowlist per attempt.** `BrowserAgentClient` and the Chromium
  launcher take an explicit ``allowed_hosts`` set with the current OpenAI
  default. The launcher also passes the same set as ``RB_ALLOWED_HOSTS`` to
  the login-browser container, so a Copilot attempt can open
  ``https://github.com/login/device`` without loosening the ChatGPT allowlist.
- **Field focus includes a real pointer click.** The login-browser agent
  scrolls the selected input into view, measures it, and clicks its center
  through CDP before xdotool typing. DOM focus alone is insufficient when
  Chromium's address bar owns operating-system focus.
- **Existing import surface selects the provider.** The batch-import request
  and UI default to ``openai`` and also accept ``github_copilot``. Before any
  record is mutated, the importer rejects an email already owned by another
  provider. The supervisor reads the persisted provider when it starts the
  browser and builds the corresponding worker.

## Risks / Trade-offs

- **Login-browser image contract.** The launcher requires the existing
  ``RB_ALLOWED_HOSTS`` input and keeps ``RB_ALLOW_ANY=0``. The pinned image
  already implements exact-host/subdomain matching over HTTPS.
- **GitHub DOM drift.** The classifier relies on stable attributes (input
  names, page paths, error phrases); undecidable pages degrade to
  ``need_help`` after a grace period instead of acting blindly, so drift
  costs an operator step, not a lockout.
- **Wrong-password lockout.** GitHub renders the error text reliably; the
  first detection is terminal and halts the record. A silent stuck page is
  pressed at most a bounded number of times before owner help.

## Migration plan

Not applicable: no database migrations (the marker and registry are
JSON files; new keys are additive), no route changes, no data backfill.

## Operator flow

The existing account-import form creates and queues the selected provider's
records. Existing OpenAI records and requests without a provider keep their
legacy behavior; no registry or marker migration is required.
