## ADDED Requirements

### Requirement: Cursor request history preserves source price availability

Cursor JSON and SSE attempts SHALL record a nullable USD total at the public mapping's dispatch rates. The request log SHALL return the stored amount in `costUsd` and `costBreakdown.totalUsd` without repricing. The dashboard SHALL distinguish unknown, calculated zero and sub-cent values in the row and details. Request valuation SHALL remain separate from client-key settlement.

#### Scenario: An operator adds prices after the request

- **WHEN** an unpriced request is followed by requests at explicit zero and positive rates, then the source is edited or removed
- **THEN** the first amount remains null, the second is zero and the third keeps the original unrounded value
- **AND** legacy zeros without usage provenance and estimates without measured usage appear as unknown

#### Scenario: Cache reporting is missing

- **WHEN** nonzero input has different ordinary and cached rates and the cached count is missing or invalid
- **THEN** the total is unknown; a reported zero instead uses the ordinary input rate
- **AND** an omitted cache rate inherits the input rate and a missing rate for a consumed category leaves the total unknown

#### Scenario: The output count is missing

- **WHEN** a terminal update supplies only the input count and no output delta was received
- **THEN** the log leaves the output measurement and cost unknown; an explicit zero count or a reported delta instead supports valuation
- **AND** the wire response and reservation keep their existing fallback behavior

#### Scenario: An operator opens the request log

- **WHEN** an operator inspects an unknown price, a known zero or a positive amount below one millionth of a dollar
- **THEN** the row and details show `—`, `$0.00` or `<$0.000001` respectively and the details distinguish a catalog estimate from a provider charge
