## ADDED Requirements

### Requirement: Gemini Web text advances only confirmed conversations

The internal Gemini Web text exchange SHALL belong to a single profile generation, client access scope, model and session. It MUST accept only an initial user text or an exact continuation of its confirmed user and assistant history. It SHALL release an owned source on every exit and bound read time, retained data and snapshot count. It MUST require current access before opening and before publishing success. It MUST NOT activate a provider, infer token usage or require a Gemini API project.

#### Scenario: Repeated visible snapshots

- **WHEN** a single reply repeats decoded text and later appends more characters
- **THEN** the numbered Responses stream emits each addition once, and the final text, public model and message identity agree with the buffered result
- **AND** only an explicit final snapshot followed by clean exhaustion, source cleanup and successful authorization can advance the conversation

#### Scenario: A turn is interrupted

- **WHEN** the provider rewrites a visible prefix, exceeds bounds, loses access, ends early or fails during delivery or cleanup
- **THEN** a connected consumer receives one sanitized failure, with no automatic retry or change to the last confirmed continuation
- **AND** early consumer exit or cancellation releases the source and preserves that continuation

#### Scenario: A client continues an existing conversation

- **WHEN** a client supplies the full confirmed history followed by one new user text in the same scope
- **THEN** the source receives only the new text and the last confirmed private identifiers
- **AND** a concurrent turn, changed scope, unsupported content or a modified history is refused before a second source opens
