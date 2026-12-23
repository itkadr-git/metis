## ADDED Requirements

### Requirement: Weighted cache share and coverage

`GET /api/reports` summary SHALL expose `cacheUsageKnownRequests`, `cacheEligibleRequests`, `cacheSampleInputTokens`, `cacheSampleCachedTokens` and `cacheHitRatio` in the selected scope. The ratio SHALL be measured cached input divided by measured input, or null for a zero denominator. Coverage SHALL compare measured with all successful normal requests. The dashboard SHALL show share and coverage together, distinguishing an unavailable share from measured zero and accepting earlier snapshots.

#### Scenario: A partially observed filtered window

- **WHEN** the successful requests report 800 cached of 1000 input, 0 of 4000, and a missing counter
- **THEN** the ratio is 0.16 and the dashboard shows 16% with coverage of 2 out of 3

#### Scenario: No usable input

- **WHEN** measured input is zero or an older snapshot lacks the sample
- **THEN** the dashboard shows no measured percentage and retains available totals
- **AND** when all successful requests lack measurements and the aggregate cached sum is zero, the card displays a dash for the unknown count
