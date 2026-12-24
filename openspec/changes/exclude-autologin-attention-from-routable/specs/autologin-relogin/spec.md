## ADDED Requirements

### Requirement: Routable count excludes matched autologin problems

The dashboard pool summary SHALL exclude an account from `routableAccounts` when its unambiguously mapped autologin record requires an operator action or is in an error state under the console's classification. The mapping SHALL prefer the onboarding account ID, then a unique case-insensitive email match, with the existing exact-upstream-identity duplicate rule. Ambiguous or unmatched records MUST NOT reduce the count. Existing autologin attention, needs-action, errors and pool reauthentication counters SHALL retain their meanings, and automatic scheduling MUST remain unchanged.

#### Scenario: Only the intersecting records are excluded

- **WHEN** 213 accounts satisfy the routing rules and 54 of them map unambiguously to 50 needs-action or error records
- **THEN** `routableAccounts` reports 159 while autologin attention remains 68
- **AND** four ambiguous or unmatched problem records do not cause an additional reduction

#### Scenario: A working account is not excluded

- **WHEN** an account's autologin record is done, queued or idle without halt or error
- **THEN** it remains eligible for `routableAccounts` under the ordinary routing rules
