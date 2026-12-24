## ADDED Requirements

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
