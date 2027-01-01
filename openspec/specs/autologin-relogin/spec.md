## Purpose

Define bounded automatic reauthentication planning and queue draining for internal browser sign-in.

## Requirements

### Requirement: Identity-to-record mapping

The scheduler SHALL map each `reauth_required` account to at most one record, preferring the marker account ID and then a unique case-insensitive email match among unowned records. Non-reauth, unmatched, and ambiguous accounts SHALL be skipped with counted reasons. An owned record MAY map to a duplicate only when owner and duplicate share non-empty ChatGPT account ID, normalized email, and workspace ID; all other ownership bypasses SHALL be rejected.

#### Scenario: Onboarding marker binds the record

- **WHEN** a reauth-required account's ID equals an autologin record's onboarding marker account ID
- **THEN** that record is the only mapping candidate for the account

#### Scenario: Email fallback for unowned records

- **WHEN** no record carries a marker for the account and exactly one unowned record holds the same email case-insensitively
- **THEN** that record is mapped

#### Scenario: Exact upstream identity duplicate uses the owned record

- **GIVEN** an autologin record is bound to an active account
- **AND** a reauth-required row has the same non-empty ChatGPT account ID, email, and workspace ID
- **WHEN** the scheduler plans automatic reauthentication
- **THEN** it maps the owned record to the duplicate for identity-aware reconciliation

#### Scenario: Similar email does not bypass ownership

- **WHEN** an owned record and a reauth-required row share only an email, lack a non-empty shared ChatGPT account ID, have different workspaces, or produce multiple candidates
- **THEN** the tick enqueues nothing for that row and counts it as unmapped or ambiguous

#### Scenario: Missing identity

- **WHEN** a reauth-required account has no matching autologin record
- **THEN** the tick enqueues nothing for it and counts it as unmapped

#### Scenario: Ambiguous identity

- **WHEN** several records carry the same marker account ID or several eligible records match the same identity
- **THEN** the tick enqueues nothing for the account and counts the match as ambiguous

#### Scenario: Non-reauth accounts are ignored

- **WHEN** a listed account is active, rate limited, quota exceeded, paused, or deactivated
- **THEN** the tick does not enqueue any record for it

### Requirement: Browser onboarding reconciles upstream identity duplicates

Successful internal browser onboarding SHALL persist credentials through the existing identity-aware account upsert. The upsert SHALL replace the canonical row for the upstream ChatGPT identity and consolidate exact duplicates with their existing usage attribution. Ordinary dashboard imports SHALL retain their configured email-overwrite behavior.

#### Scenario: Successful sign-in removes an exact duplicate

- **GIVEN** an active canonical row and a `reauth_required` row share the same upstream ChatGPT account ID, email, and workspace ID
- **WHEN** internal browser onboarding receives valid fresh OAuth credentials for that identity
- **THEN** it refreshes the canonical row to active and consolidates the duplicate through the identity-aware repository path
- **AND** the onboarding marker points to the surviving canonical account ID

#### Scenario: Ordinary import remains unchanged

- **WHEN** the dashboard imports credentials without browser reauthentication
- **THEN** the account service uses the ordinary configured slot upsert and does not enable identity reconciliation implicitly

### Requirement: Enqueue-only eligibility with claim-gate respect

The scheduler core SHALL write only to the existing durable autologin queue and SHALL NOT claim attempts, heartbeat, finish attempts, or start a browser. Within one tick it SHALL enqueue a mapped record only when the record has complete sign-in credentials, no halt flag, a failure count below the claim failure budget, no active attempt, no cooldown remaining from its last attempt, and no existing queue entry; duplicate suppression SHALL keep one queue entry per record.

#### Scenario: Eligible record joins the queue

- **WHEN** a reauth-required account maps to a record with complete credentials and no gate blocking it
- **THEN** the record is appended to the existing autologin queue

#### Scenario: Cooldown defers re-enqueue

- **WHEN** the mapped record's last attempt is within the claim retry gap
- **THEN** the tick does not enqueue it and counts it as cooling down

#### Scenario: Duplicate suppression

- **WHEN** the mapped record already has a queue entry or an active attempt
- **THEN** the tick does not enqueue it again and counts the skip

#### Scenario: Scheduler never drives attempts

- **WHEN** any tick runs against the autologin store
- **THEN** no attempt claim, heartbeat, or finish call is made and no browser process is started

### Requirement: Bounded per-tick work

Each tick SHALL examine at most a fixed number of Metis accounts and SHALL write at most a fixed number of queue entries. Truncation SHALL be reported in the tick result, and work beyond a budget SHALL remain available to later ticks. A truncated scan SHALL advance a deterministic cursor so that successive ticks examine the remaining accounts instead of repeatedly selecting the same prefix. The cursor MAY reset on scheduler restart.

#### Scenario: Scan budget truncates deterministically

- **WHEN** the listed accounts exceed the scan budget
- **THEN** the tick examines the first accounts in a deterministic order, reports the truncation, and counts the accounts it did not examine

#### Scenario: Later tick reaches the deferred account

- **GIVEN** an eligible reauthentication account is beyond the first bounded scan prefix
- **WHEN** a later scheduler tick runs with the same account ordering
- **THEN** the scan cursor reaches that account and its mapped record remains eligible for enqueueing

#### Scenario: Enqueue budget bounds queue writes

- **WHEN** more eligible records remain than the enqueue budget
- **THEN** the tick writes only that many entries and counts the rest as deferred

### Requirement: No secret disclosure

The tick result and scheduler logs SHALL contain only autologin record numbers, counts, and skip reasons; they SHALL NOT contain emails, passwords, TOTP secrets, refresh tokens, or any credential material.

#### Scenario: Report without secrets

- **WHEN** a tick maps accounts holding stored credentials
- **THEN** the tick result and every log line contain no credential or email values

### Requirement: Queue-draining attempt launcher

The supervisor SHALL claim at most one queued record per drain through `LocalAutologinStore.claim_attempt` with `manual=False`. Each drain SHALL inspect at most 25 candidates in queue order. A truncated all-blocked scan SHALL resume with the first deferred candidate on the next eligible drain. Only a successful claim removes an item. The supervisor MUST preserve the single-attempt, cooldown, halt and failure gates.

#### Scenario: Oldest queued record is claimed first

- **WHEN** the queue holds more than one eligible record
- **THEN** the drain claims the oldest queued record and leaves the rest queued in order

#### Scenario: Gate-bounced entries stay queued

- **WHEN** the first queued entries are bounced by a claim gate (halt, exhausted failure budget, or incomplete credentials) while a later entry passes
- **THEN** the drain keeps the bounced entries queued in order, starts the passing record's worker, and reports the bounced record numbers

#### Scenario: Drain is suppressed while an attempt is active

- **WHEN** any sign-in attempt is currently active
- **THEN** the drain claims nothing, starts nothing, and leaves the queue unchanged until the active attempt ends

#### Scenario: Bounded candidate scan

- **WHEN** more queue entries than the fixed per-drain candidate budget are bounced
- **THEN** the drain examines only that fixed number of entries and leaves the rest untouched for the next drain

#### Scenario: Drained attempts use the automatic claim gates

- **WHEN** the drain claims a record whose halt flag or failure budget would stop an automatic attempt
- **THEN** the record is bounced exactly as a manual=False claim requires and no worker is started for it

#### Scenario: The first page is blocked

- **GIVEN** 25 blocked entries followed by an eligible entry
- **WHEN** two eligible drains run
- **THEN** the second reaches the deferred entry even after removal of an earlier blocked record
- **AND** the durable order of blocked records is preserved

#### Scenario: Timing gates and cancellation

- **WHEN** automatic claims are attempted before and at the 90-second global interval or 30-minute per-record interval
- **THEN** the earlier claim is denied and the boundary claim is eligible if all other gates pass
- **AND** a global wait never changes the next eligible record

#### Scenario: A pending worker is cancelled before startup

- **WHEN** the owner cancels an attempt before the worker coroutine first runs
- **THEN** its lease is released, the cancellation consumes no failure and a late outcome cannot settle a replacement

#### Scenario: An unreadable credential file belongs to one record

- **WHEN** a single record's stored credentials cannot be decrypted
- **THEN** the scheduler and drain skip that record without disclosing its contents or preventing a healthy record from starting

### Requirement: Single owned relogin loop

While the internal autologin backend is enabled, the application lifespan SHALL run the scheduler tick and the bounded queue drain as one owned loop task with a fixed cadence and SHALL NOT start a second loop for either work item. When no internal browser factory is configured, the lifespan SHALL start no loop at all.

#### Scenario: Internal backend starts one owned loop

- **WHEN** the application starts with the internal autologin backend enabled
- **THEN** exactly one owned task runs the scheduler tick and the bounded queue drain

#### Scenario: Repeated start calls create no second loop

- **WHEN** the loop start is invoked again while the owned loop task is alive
- **THEN** no second loop task is created

#### Scenario: Half-configured internal backend starts no loop

- **WHEN** the internal backend is enabled but no internal browser factory is configured
- **THEN** no relogin loop task is created and queue drains are rejected

### Requirement: Shutdown and backend gating

On shutdown the application SHALL cancel and await the relogin loop, the SMS autopilot loop, and every attempt worker, and SHALL reject new starts afterward. When the internal backend is not enabled, the lifespan SHALL NOT create the relogin loop or modify the autologin queue, and the manual start path SHALL keep claiming with `manual=True`.

#### Scenario: Shutdown cancels and awaits owned tasks

- **WHEN** the application shuts down
- **THEN** the relogin loop, the SMS autopilot loop, and every attempt worker are cancelled and awaited, and new starts are rejected

#### Scenario: Other backends stay dormant

- **WHEN** the application starts with any other autologin backend
- **THEN** no relogin loop task is created and the autologin queue is modified only by explicit operator actions

#### Scenario: Manual start behavior is unchanged

- **WHEN** an operator starts a sign-in attempt for a record
- **THEN** the claim uses `manual=True` (resetting the failure budget and halt flag) and the SMS autopilot keeps its single-owner loop


### Requirement: Startup recovers stale browser ownership

Before the relogin scheduler starts, the supervisor SHALL reconcile a durable active attempt left by a replaced process. It SHALL remove only browser containers matching the attempt's record and the Metis owner label, then finish that attempt as `failed/cancelled` without consuming a failure. If cleanup fails, the attempt SHALL remain active and no replacement attempt SHALL start. Startup without a durable active attempt SHALL NOT remove browsers.

#### Scenario: A stale browser is recovered

- **GIVEN** a durable active attempt and its stale Metis-owned browser after process replacement
- **WHEN** startup reconciliation runs
- **THEN** only that record's labelled containers are removed and the attempt ends as cancelled without a new failure

#### Scenario: Cleanup fails closed

- **GIVEN** the same stale attempt but a failing Docker cleanup
- **WHEN** startup reconciliation runs
- **THEN** the attempt remains active and no replacement attempt is started

#### Scenario: No durable attempt exists

- **WHEN** startup reconciliation runs without an active durable marker
- **THEN** no container cleanup is invoked and unrelated browsers remain untouched


### Requirement: Automatic queue is limited to reauthentication

The relogin tick SHALL enqueue only records mapped to a `reauth_required` Metis account. Primary `onboarding=pending` records SHALL NOT be enqueued automatically, regardless of credential completeness or retry cooldown. An explicit operator-started sign-in remains available through the existing manual attempt path.

#### Scenario: A primary pending record is left untouched

- **GIVEN** a complete primary pending record with no queue entry and no active attempt
- **WHEN** its retry cooldown has expired and the scheduler ticks
- **THEN** no queue entry is added and no browser attempt is started automatically

#### Scenario: Reauthentication still starts

- **GIVEN** a record mapped to a `reauth_required` Metis account and eligible through the ordinary gates
- **WHEN** the scheduler ticks
- **THEN** only that reauthentication record is appended to the durable queue

### Requirement: Stale active states are recovered without a fresh lease

Startup reconciliation SHALL also find active-looking states whose heartbeat is older than the active lease even when `current_attempt` is absent. It SHALL apply the same targeted browser cleanup and cancelled settlement without incrementing failures. A cleanup failure SHALL preserve the active gate.

#### Scenario: A stale running record has no current lease

- **GIVEN** a `running` record whose heartbeat is older than the active lease and whose attempt marker is stale
- **WHEN** startup reconciliation runs
- **THEN** only that record's owned containers are removed and its state becomes `failed/cancelled` without a new failure

### Requirement: Dashboard autologin attention uses the console categories

The internal autologin coverage SHALL count records requiring an operator action separately from records in an error state using the console's precedence: active browser work is excluded, phone/SMS/help/owner-wait/parked records require action, and failed/rate-limited/halted/error-carrying records are errors unless already classified as active or requiring action. Done, idle, queued and otherwise healthy records MUST NOT inflate the total. The classification SHALL include supported non-OpenAI records while automatic Codex scheduling remains restricted to OpenAI records.

The dashboard pool summary SHALL expose total autologin attention as the sum of those needs-action and error counts and SHALL expose both components. Existing pool `reauth_required`, scheduler-ready, pending, stopped and missing-credential counters SHALL retain their distinct meanings. The dashboard SHALL display all three autologin values in every shipped locale.

#### Scenario: Dashboard and console reconcile

- **WHEN** the autologin console contains 50 records requiring action and 16 error records
- **THEN** the dashboard reports 66 total autologin attention records with components 50 and 16
- **AND** a pool containing 12 reauthentication-required accounts still reports 12 in its separate reauthentication counter

#### Scenario: Running and healthy records are excluded

- **WHEN** records are actively signing in, done, queued or idle without halt or error
- **THEN** they do not increment needs-action, errors or total attention

#### Scenario: Non-OpenAI records do not affect Codex scheduling

- **WHEN** a supported Grok autologin record has a matching email or identity and requires an operator action
- **THEN** it is included in autologin attention
- **AND** it is never enqueued by the Codex relogin scheduler

### Requirement: Rejected native CAPTCHA action falls back to measured coordinates

When the browser agent's native CAPTCHA action is unavailable or returns `false`, the browser client SHALL issue the measured coordinate click supplied by the sign-in driver. A successful native action SHALL complete without a second click, and transport or protocol failures SHALL NOT trigger a fallback click.

#### Scenario: Native action rejects a visible checkbox

- **GIVEN** the sign-in driver supplies measured coordinates for a visible CAPTCHA checkbox
- **WHEN** the native CAPTCHA action returns `false`
- **THEN** the client issues exactly one click at those coordinates and reports the fallback as accepted

#### Scenario: Native action succeeds

- **WHEN** the native CAPTCHA action returns `true`
- **THEN** no coordinate click is issued

#### Scenario: Transport failure remains an error

- **WHEN** the native CAPTCHA action fails at the transport or protocol layer
- **THEN** the client raises the browser control error and does not issue a fallback click

### Requirement: Bounded recovery from Google sign-in identifier

When the OpenAI sign-in browser reaches `accounts.google.com/v3/signin/identifier`, the worker SHALL try the native OpenAI login page once per attempt. It SHALL NOT treat the Google identifier as a phone challenge or submit stored credentials there. If the Google identifier recurs, it SHALL report a distinct federated sign-in blocker.

#### Scenario: Federated identifier is mistaken for a phone challenge

- **WHEN** the worker reaches the Google identifier with a field for email or phone
- **THEN** it navigates once to the native OpenAI login page without requesting a phone number.

#### Scenario: Federated sign-in redirect recurs

- **WHEN** the worker encounters the Google identifier again after native recovery
- **THEN** it reports the federated sign-in blocker without submitting any credential or repeating recovery.

### Requirement: Parked owner challenges require explicit intervention

Automatic scheduling and nonmanual claims SHALL refuse parked attempts even after the retry gap and even if an old record lacks a halt flag. A newly parked attempt SHALL retain the last owner-facing step, halt automatic retries and consume no failure. An explicit manual start SHALL remain possible through the ordinary ownership checks.

#### Scenario: An email challenge times out

- **WHEN** a browser waits for an email code and reaches its owner timeout
- **THEN** the attempt closes as parked with step `email_code`, the failure counter is unchanged and the next automatic tick cannot restart it

#### Scenario: An email wait is cancelled or interrupted

- **WHEN** an operator ends the current email wait, the browser fails during that wait, or startup recovers an interrupted email challenge
- **THEN** the record remains parked at `email_code` without consuming a failure or scheduling another attempt

#### Scenario: An older email challenge lacks a halt flag

- **WHEN** a failed or expired owner wait still has step `email_code` and no halt flag
- **THEN** the planner and queue refuse an unattended start even after cooldown and the console shows the manual hold

#### Scenario: A legacy parked record is already queued

- **WHEN** the queue contains an old `parked` record with no halt and the retry gap has elapsed
- **THEN** the automatic claim refuses it and the operator can still resume explicitly

### Requirement: Pool status distinguishes routing and sign-in records

The overview SHALL show rate-limited accounts and reauthentication accounts still routable. It SHALL distinguish running, queued, cooling-down, stopped and missing sign-ins and count current email challenges and provider blocks. All locales SHALL separate console alerts from current pool problems. Each alert SHALL count once under reauthentication, active, rate-limited or other records, retaining the original console totals.

#### Scenario: Historical alerts overlap functioning accounts

- **WHEN** the console includes parked or failed attempts on active and rate-limited accounts and records outside the Codex pool
- **THEN** the dashboard shows their separate contribution to console totals without treating them as current reauthentication requirements

#### Scenario: Reauthentication and routability overlap

- **WHEN** 14 of 224 accounts require sign-in, 11 are still eligible, 184 are active and 26 are rate-limited
- **THEN** the overview explains the 195 eligible accounts and the three blocked by sign-in
- **AND** one pending, eleven stopped and two missing records account for all fourteen sign-in requirements

### Requirement: Current automatic sign-in stops have a reconciled breakdown

The overview SHALL expose an optional `autologinStoppedReasons` map of fixed diagnostic codes to nonnegative counts, covering each account classified as stopped by the planner exactly once. It SHALL preserve the existing categories, scheduling, recovery links and retry gates. Neither identities nor free-form diagnostics SHALL enter this map. The dashboard SHALL render the breakdown when present, preserving legacy totals when absent.

#### Scenario: Mixed attempts and current stops

- **WHEN** a stopped email wait, a stopped provider block, an ambiguous match and a halt without a reason coexist with a live email wait and an active account with a past failure
- **THEN** only the four current stops contribute to the breakdown, each with its own code
- **AND** the live wait remains pending and the old failure remains in sign-in records

### Requirement: Pool snapshots identify automatic sign-in coverage

Each newly collected dashboard overview SHALL expose `summary.pool.autologinCoverage` as `measured`, `connector` or `read_error`. Only measured coverage SHALL include recovery, blocker and console counts, including true zeros. The collector MUST preserve account and routing metrics, snapshot freshness semantics and identity redaction independently of coverage. A coverage read MUST NOT enqueue work, contact a connector or disclose raw diagnostics.

#### Scenario: An external connector handles sign-in

- **WHEN** the collector uses the connector configuration
- **THEN** every overview period reports `connector` and omits the unmeasured sign-in fields while keeping current reauthentication and routing counts

#### Scenario: The collector cannot read local sign-in state

- **WHEN** reading the internal registry or queue fails during collection
- **THEN** the overview reports `read_error` without sign-in metrics, paths or failure details
- **AND** the next successful collection replaces that status and publishes measured counts

#### Scenario: The internal planner finds no matching records

- **WHEN** the store is readable and two accounts requiring sign-in have no matching record
- **THEN** the overview reports `measured`, two missing credentials, zero ready, pending and stopped, and the measured console totals

#### Scenario: Stored generations predate coverage status

- **WHEN** the dashboard reads an earlier snapshot without the coverage field
- **THEN** it preserves the supplied totals and omits absent sign-in fields without synthesizing zeros or refreshing on the request path

### Requirement: Dashboard ranges share one sign-in measurement

The three ranges of one published dashboard generation SHALL share current account summaries, routing and sign-in totals. The internal coverage scan MUST read the registry and queue at most once each, outside the request event loop. Each generation MUST measure anew. Period-specific traffic MUST retain its own window. The measurement MUST NOT change queue state, sign-in decisions, permissions or routing.

#### Scenario: An operator compares dashboard ranges

- **WHEN** sign-in state changes after the first measurement in a generation
- **THEN** the 1-day, 7-day and 30-day views show the same current accounts and pool values while their activity reflects each range
- **AND** the next published generation reflects the change

#### Scenario: The registry contains many records

- **WHEN** a background generation includes mixed providers and unreadable individual records
- **THEN** a single registry and queue read suffices for all three ranges, with existing provider filters and per-record classifications
- **AND** unrelated requests can progress during the local scan

#### Scenario: One collection fails to read shared state

- **WHEN** a sign-in measurement returns `read_error`
- **THEN** all ranges show that status for the generation and wait until the next collection to retry
- **AND** connector mode performs no internal scan

#### Scenario: Large overview responses are prepared

- **WHEN** the collector converts each period to its published representation
- **THEN** other ready work on the event loop can progress between periods and readers see only a complete generation

#### Scenario: Collection is cancelled during a local read

- **WHEN** the owner cancels a generation with a sign-in scan in progress
- **THEN** it retains ownership until the scan settles and propagates cancellation without publishing a partial generation
