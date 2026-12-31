## ADDED Requirements

### Requirement: Current automatic sign-in stops have a reconciled breakdown

The overview SHALL expose an optional `autologinStoppedReasons` map of fixed diagnostic codes to nonnegative counts, covering each account classified as stopped by the planner exactly once. It SHALL preserve the existing categories, scheduling, recovery links and retry gates. Neither identities nor free-form diagnostics SHALL enter this map. The dashboard SHALL render the breakdown when present, preserving legacy totals when absent.

#### Scenario: Mixed attempts and current stops

- **WHEN** a stopped email wait, a stopped provider block, an ambiguous match and a halt without a reason coexist with a live email wait and an active account with a past failure
- **THEN** only the four current stops contribute to the breakdown, each with its own code
- **AND** the live wait remains pending and the old failure remains in sign-in records
