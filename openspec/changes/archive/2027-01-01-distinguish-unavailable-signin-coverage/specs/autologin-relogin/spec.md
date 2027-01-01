## ADDED Requirements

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
