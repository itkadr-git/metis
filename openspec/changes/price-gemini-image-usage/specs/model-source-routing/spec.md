## ADDED Requirements

### Requirement: Gemini image operations use explicit modality pricing

Internal Gemini generation and editing SHALL use only the selected mapping's reviewed image rates for admission, valuation and settlement. Dollar reservations SHALL use the bounded token budgets at the highest configured input and output rates. Only consistent final usage MAY provide a price. The log SHALL retain the full estimate and the key SHALL debit the total truncated once to whole microdollars. The adapter MUST NOT publish rates or native billing metadata to clients.

#### Scenario: Mixed output and a final snapshot

- **WHEN** a generation or edit reports a complete TEXT and IMAGE output split, input, cache and thinking counters in JSON or the final SSE snapshot
- **THEN** the estimate prices the effective prompt once, the cached subset at its configured rate, the image tokens at the image rate, and the remaining output including thinking at the text rate
- **AND** a later local raster failure does not repeat or erase a completed debit

#### Scenario: A price cannot be established

- **WHEN** the rate card is missing, a required split is absent or inconsistent, or a cache discount cannot be determined
- **THEN** the recorded estimate is null, token-only keys retain measured usage and a dollar-limited request fails with no delivered file or silent retry
- **AND** a dollar-limited attempt without rates is refused before provider I/O

#### Scenario: Rates change or a mapping is refreshed

- **WHEN** a reviewed tariff changes before generation or an existing mapping is rediscovered
- **THEN** stale admission cannot send content under different rates and configuration refresh preserves operator pricing
