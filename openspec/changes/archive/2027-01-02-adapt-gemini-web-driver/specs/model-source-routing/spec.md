## ADDED Requirements

### Requirement: Gemini Web driver replies remain bound to one authorized text turn

A prepared web client SHALL serve a text turn only while the owning scope remains authorized and the exact requested upstream identifier is uniquely available. Each turn SHALL start a fresh chat at the prior confirmed position and release its reply stream on every exit. The adapter MUST keep driver diagnostics, thoughts, raw deltas, private identifiers and provider media out of Responses.

#### Scenario: An exact model returns cumulative text

- **WHEN** an available model returns one visible candidate with a finished status and matching final chat position
- **THEN** the exchange uses the decoded cumulative text and confirms the identifiers only after the driver stream has closed and delivery has succeeded
- **AND** the next turn sends only the new question with the confirmed position, even if the old chat is mutated later

#### Scenario: The client or reply is unsuitable

- **WHEN** the account is unavailable or the model is missing, ambiguous, disabled or resolves to a different identifier
- **THEN** the adapter refuses the turn before sending a question
- **AND** an ambiguous candidate, nontext output, unfinished reply, changed final position, access loss or stream failure prevents confirmation and produces a sanitized failure for a connected caller

#### Scenario: The consumer disconnects

- **WHEN** delivery is interrupted with a driver stream still open
- **THEN** the exchange releases the stream before accepting a new turn, retains the previous confirmed position and leaves the caller-owned client available to its owner
