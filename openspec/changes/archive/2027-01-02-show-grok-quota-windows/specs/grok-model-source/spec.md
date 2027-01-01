## ADDED Requirements

### Requirement: Operators can distinguish weekly and monthly Grok quota observations

The account row and operator overview SHALL show the stored tariff, used and remaining percentages, available period ends and individual observation times for weekly and monthly Grok quotas. The interface MUST distinguish missing, retained and exhausted values, localize failed window labels and avoid inferring a reset time. Reading either surface MUST NOT start inference or provider synchronization.

#### Scenario: Only one window updates

- **WHEN** a refresh confirms only one quota window
- **THEN** only that window advances its confirmation time and the other retains its prior values and known time across reloads
- **AND** a legacy failed window with no known confirmation time never inherits the newer observation time

#### Scenario: The monthly plan changes or billing fails

- **WHEN** a successful monthly observation changes a known plan to a different known plan
- **THEN** the previous and current plan are visible until the next successful monthly update
- **AND** failure of both billing reads preserves the last good observation and marks it as historical after a newer catalog success

#### Scenario: Quota and period boundaries

- **WHEN** usage is zero, exhausted or unknown
- **THEN** remaining quota is respectively 100%, 0% or unknown, and a negative usage cannot create extra quota
- **AND** calendar dates keep their day, timestamps with offsets use local time and invalid period text is withheld

#### Scenario: A restricted overview is read

- **WHEN** a preset or implicit administrator with full account read, account write and conversation read grants opens any overview period
- **THEN** the snapshot shows up to three recent account observations, the total with observations and a link to the Grok inventory, without account keys, personal identity or monetary balances
- **AND** other readers receive no quota projection and their UI hides any cached copy
