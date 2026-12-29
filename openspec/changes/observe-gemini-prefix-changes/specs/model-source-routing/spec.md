## ADDED Requirements

### Requirement: Signed Gemini replay checks effective ordered functions

A Gemini function result SHALL remain replayable when only client wrapper defaults or member order change and the ordered native declarations are byte-identical. Modified effective declarations, including reordered schema members, MUST invalidate the signed prefix before upstream I/O. Tool choice on the next step SHALL remain independent.

#### Scenario: An equivalent client resubmits the same declaration

- **WHEN** a caller adds `strict: false` to the same declared function while returning a signed result
- **THEN** the original native model parts and paired result are forwarded in order
- **AND** changing a parameter type or the serialized order of its schema fields is refused locally

### Requirement: Gemini prefix observations distinguish history from schemas

Internal Gemini dispatch SHALL compare effective history and declarations within a bounded, expiring, scoped baseline. Only completed, settled and authorized attempts may advance it. Late completions MUST NOT overwrite newer evidence. Diagnostic events SHALL include only change categories and observed token counts, preserving unknown cache counts. They MUST NOT affect model input, routing, signed replay or accounting.

#### Scenario: A transcript grows, slides and is summarized

- **WHEN** a caller appends history, drops two leading messages with verified overlap and then replaces the transcript with a summary
- **THEN** the first two continuations record overlap and the summary records a reset
- **AND** the same explicit conversation remains in use

#### Scenario: Comparing the transmitted function declarations

- **WHEN** a caller repeats a declaration, reorders its schema fields, then changes a parameter type
- **THEN** the events distinguish unchanged, reordered and changed declarations and record the respective provider counters
- **AND** an intervening failure or cancellation does not replace the last successful comparison point
