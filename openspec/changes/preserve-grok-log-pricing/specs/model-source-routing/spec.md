## ADDED Requirements

### Requirement: Grok request history distinguishes missing prices from zero

Grok JSON and SSE request logs SHALL use the public model's configured token rates and observed usage. Undetermined totals SHALL remain null in storage and in `costUsd` and `costBreakdown.totalUsd`. Known zero SHALL remain numeric zero. Reading history MUST NOT reprice Grok with current or OpenAI rates. The dashboard SHALL distinguish unknown, zero and sub-cent positive amounts. This distinction MUST NOT change key settlement.

#### Scenario: Missing and explicit zero rates

- **WHEN** a key uses an unpriced model and then uses it with explicit zero rates
- **THEN** the first amount remains unknown and the second is zero even after rates change
- **AND** legacy Grok zeroes without usage provenance appear as unknown

#### Scenario: Incomplete observations

- **WHEN** usage is absent, any consumed token category lacks a rate, or an unknown cache split affects the price
- **THEN** the recorded total is unknown
- **AND** an omitted cache rate inherits the input rate, allowing a total when the split does not affect cost

#### Scenario: Narrow request log columns

- **WHEN** a positive Grok amount below one millionth of a dollar appears in the default or a manually narrowed cost column
- **THEN** its full formatted value remains inside the column and the operator's saved width is respected
