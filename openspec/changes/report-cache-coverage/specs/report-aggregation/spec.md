## ADDED Requirements

### Requirement: Permanent measured cache sample

The report fold and its raw complement SHALL sum measured requests, their input and their cached input under the existing dimensions. Only successful normal requests with an unambiguous nonnegative cached count no greater than known input qualify. Missing counters MUST NOT enter either token sum. Historical buckets without these measures SHALL contribute to the successful-request population but not to the measured sample.

#### Scenario: Retention and old buckets

- **WHEN** a report combines a historical bucket without coverage data, recent folded traffic whose raw logs were pruned and an unfurled tail
- **THEN** measured counts and token sums survive exactly once, and previous totals and filters still apply

#### Scenario: Large prefix diagnostic

- **WHEN** one successful request with over 5000 input tokens reports a cached count and another omits it
- **THEN** only the measured request contributes to the thread cache ratio, and both remain in thread traffic
