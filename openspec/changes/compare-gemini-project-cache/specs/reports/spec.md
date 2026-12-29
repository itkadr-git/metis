## ADDED Requirements

### Requirement: Bounded retained Gemini cache comparison

An internal comparison SHALL read retained normal Gemini API attempts for two distinct selected sources, one exact client key and public model in a shared half-open UTC window of at most seven days. It SHALL report each source separately in the requested order, with successful requests as the coverage denominator. Only valid explicit provider observations SHALL contribute to the weighted cache share. No measured input SHALL yield a null share.

#### Scenario: Equal continuations, unequal measurements

- **WHEN** one source reports 800 of 1000 input, zero of 4000, then no counter, and a second reports a different series on the same inputs
- **THEN** the first shows 16% with two of three known, one explicit zero and one missing observation
- **AND** the second uses only its own observations

#### Scenario: Missing retained data

- **WHEN** no matching rows remain for one side of the comparison
- **THEN** that side shows zero eligible requests and a null share without borrowing folded or unrelated traffic
