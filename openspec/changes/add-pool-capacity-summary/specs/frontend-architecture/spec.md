# Dashboard pool summary

## ADDED Requirements

### Requirement: Dashboard pool availability counts

`GET /api/dashboard/overview` SHALL include `summary.pool` for newly built snapshots, with nonnegative integer `totalAccounts`, `activeAccounts`, `routableAccounts`, `reauthRequiredAccounts` and `expiredSubscriptionAccounts`. The dashboard main panel SHALL display these counts with English and Russian labels.

#### Scenario: Mixed account states
- **WHEN** the pool contains active, paused, quota-blocked, deactivated and reauthentication-required accounts
- **THEN** the total includes all listed accounts, and active counts only persisted active accounts
- **AND** routable counts active accounts plus reauthentication-required accounts that pass the existing token eligibility rule, independent of any particular request's routing gates
- **AND** all reauthentication-required accounts count toward credential attention, whether routable or blocked
- **AND** pending deletions are excluded

#### Scenario: A recorded subscription expires
- **WHEN** a listed account has a recorded expiry date earlier than the current UTC calendar date
- **THEN** it counts toward expired-subscription attention independently of routing and reauthentication state
- **AND** expiry today, a missing expiry date, and Free plan alone do not count as expiry

### Requirement: Dashboard pool capacity by quota window

The pool summary SHALL include nonnegative `capacityCreditsPrimary`, `capacityCreditsSecondary` and `capacityCreditsMonthly`, summing known nominal capacity of routing-status eligible accounts in each window. The dashboard SHALL label the values individually as 5h, 7d and 30d credits.

#### Scenario: Paid and monthly-only plans
- **WHEN** the pool contains routable paid and monthly-only accounts
- **THEN** a monthly-only account contributes only to monthly credits, and missing capacity contributes no credits
- **AND** inactive and blocked accounts contribute nothing, while lack of usage samples does not omit known nominal plan capacity

#### Scenario: Empty or older snapshot
- **WHEN** a new snapshot contains no accounts
- **THEN** it includes zero counts and capacities
- **WHEN** a snapshot predates this summary
- **THEN** the dashboard still opens and omits the pool panel until summary data is available
