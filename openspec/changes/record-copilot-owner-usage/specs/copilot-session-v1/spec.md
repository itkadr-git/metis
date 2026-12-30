# Spec Delta

## ADDED Requirements

### Requirement: Copilot session metrics replace cumulative snapshots

After a valid assistant response, the adapter SHALL read `session.usage.getMetrics` before stopping the runtime and SHALL replace the stored session snapshot with its cumulative token, cache, premium-request and nano-AIU values. It MUST NOT add a cumulative snapshot to previous totals. The observation time, owner, account and model SHALL remain bound to that session. Missing values SHALL remain null and SHALL NOT be presented as zero or currency.

#### Scenario: Second turn does not double-count usage

- **GIVEN** a session whose first metrics snapshot reports 100 input tokens
- **WHEN** the second snapshot reports 200 cumulative input tokens
- **THEN** the stored session reports 200 input tokens rather than 300 and records the new observation time

#### Scenario: Metrics outage does not repeat model work

- **GIVEN** an assistant response whose metrics RPC fails
- **WHEN** the turn completes
- **THEN** the prompt is sent once, the turn count increases once, previous metrics remain stored and the response carries `copilot_usage_unavailable`

### Requirement: Owner usage is readable without restoring model access

`GET /api/provider-accounts/copilot/usage?accountKey=...` SHALL return only sessions belonging to the authenticated owner and account, with per-session timestamps, turn counts, safe errors and metrics. Aggregate fields SHALL sum known values and SHALL be null when no observation exists. The read SHALL require ownership but SHALL NOT require an active or unexpired grant and SHALL NOT invoke the SDK, restore access or expose prompts, content or credentials.

#### Scenario: Revocation preserves history but not new work

- **GIVEN** an owned session with recorded usage whose account is later revoked
- **WHEN** the owner reads usage and attempts another turn
- **THEN** usage remains available without an SDK call and the new turn is refused

#### Scenario: Another owner receives no usage

- **GIVEN** sessions owned by users A and B
- **WHEN** B requests A's account usage
- **THEN** B receives safe not-found and no session or aggregate data from A
