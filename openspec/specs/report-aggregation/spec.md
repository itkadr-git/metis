# report-aggregation Specification

## Purpose
Governs how dashboard reports are assembled from permanent time-bucketed aggregates plus the not-yet-folded raw complement, so historical totals, filter dimensions, and distinct conversation counts survive raw request-log retention and stay correct for any requested timezone. Long report windows previously scanned raw rows until they timed out and every filter change re-ran the full report; this capability bounds that work by preferring folded history, keeping filter options and report caching lightweight, and limiting exact speed metrics to short windows with explicit disclosure.
## Requirements
### Requirement: Permanent report aggregates
Permanent buckets SHALL preserve counts of requests, errors and cancellations, token totals, cost, first activity, active accounts and distinct normalized conversations by account, API key, model and User-Agent. Reports SHALL use the requested timezone and read folded history and its raw complement in one snapshot without overlap. Partial buckets SHALL use raw data, subject to the same sub-hour retention limits as hourly statistics.

#### Scenario: Historical and live data coexist
- **GIVEN** a fold watermark inside the report window
- **WHEN** a filtered report is requested
- **THEN** folded rows and raw rows contribute exactly once and totals match the unfurled raw history

#### Scenario: Retention and lifecycle changes
- **WHEN** retention prunes raw logs
- **THEN** it SHALL wait for report fold coverage and report totals SHALL remain available
- **AND** account soft delete, hard delete and consolidation SHALL mirror report aggregates under the shared fold lock

### Requirement: Lightweight filter options
`GET /api/reports/options` SHALL apply the report date, timezone, account and API-key scope and return distinct models and nonblank User-Agent groups without running speed or full-report aggregates. It SHALL use dashboard authentication and the same date-range validation as reports.

#### Scenario: Filter catalog loads
- **WHEN** the report page loads or its scope changes
- **THEN** it SHALL request options from the dedicated endpoint instead of a second full report

### Requirement: Bounded speed work
Exact speed medians SHALL only run for date windows of at most seven days. Longer windows SHALL retain zero-valued numeric speed fields for compatibility, return `speedMetricsAvailable=false` and the maximum supported speed-window size and SHALL NOT execute median SQL. The dashboard SHALL explain the omission and hide unavailable speed charts.

#### Scenario: Ninety-day report
- **WHEN** an operator requests a 90-day report
- **THEN** the report SHALL return aggregate totals without running raw median calculations
- **AND** the page SHALL state that speed metrics require a window of seven days or less

### Requirement: Bounded report caching
Each process SHALL cache successful reports and options for at most 60 seconds per normalized filter key, bound entry count and coalesce concurrent requests. It SHALL NOT cache failures or cancelled loads. Browser queries SHALL stay fresh for five minutes without polling or automatic retries. Reports SHALL expose their server generation time. The page SHALL show that time and provide a refresh control.

#### Scenario: Concurrent identical reports
- **WHEN** concurrent requests use the same report filters
- **THEN** at most one aggregate computation SHALL populate their shared cache result

#### Scenario: Cached result during an unrelated slow computation
- **GIVEN** an unexpired cached result and an unrelated report computation in progress
- **WHEN** the cached report is requested
- **THEN** it SHALL return without waiting for the unrelated computation
- **AND** uncached computations SHALL remain bounded across requests by a cache instance initialized before requests are accepted

#### Scenario: Failed computation
- **WHEN** a computation fails or is cancelled
- **THEN** the next request SHALL be able to compute a fresh result

### Requirement: Permanent measured cache sample

The report fold and its raw complement SHALL sum measured requests, their input and their cached input under the existing dimensions. Only successful normal requests with an unambiguous nonnegative cached count no greater than known input qualify. Missing counters MUST NOT enter either token sum. Historical buckets without these measures SHALL contribute to the successful-request population but not to the measured sample.

#### Scenario: Retention and old buckets

- **WHEN** a report combines a historical bucket without coverage data, recent folded traffic whose raw logs were pruned and an unfurled tail
- **THEN** measured counts and token sums survive exactly once, and previous totals and filters still apply

#### Scenario: Large prefix diagnostic

- **WHEN** one successful request with over 5000 input tokens reports a cached count and another omits it
- **THEN** only the measured request contributes to the thread cache ratio, and both remain in thread traffic
