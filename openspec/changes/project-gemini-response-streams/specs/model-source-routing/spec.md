# Spec Delta

## ADDED Requirements

### Requirement: Gemini response projection has one authoritative outcome

For one Gemini candidate the adapter SHALL stream visible text in numbered events and use the same terminal for JSON, preserving the public model, item IDs and final usage. It MUST bound retained data and omit native diagnostics, signatures and thought text. Only STOP followed by clean EOF may produce `response.completed`. A text token limit SHALL produce `response.incomplete` with `max_output_tokens`.

#### Scenario: Text and a trailing usage snapshot

- **WHEN** a provider streams text, STOP and a usage-only trailer
- **THEN** the first text is available before EOF, the terminal and buffered result agree and the final counters replace earlier cumulative observations

#### Scenario: Provider error inside HTTP 200

- **WHEN** an error, a blocked candidate, a malformed response or a premature end occurs, including an error after STOP
- **THEN** one sanitized `response.failed` and the matching source failure are recorded, and buffered collection raises the equivalent forwarding error
- **AND** no later event can replace the failure with success

#### Scenario: Tool issuance requires successful termination

- **WHEN** the provider includes a function call
- **THEN** the adapter withholds actionable events until successful termination and exposes the same public items for scoped history and response delivery
- **AND** a failed or incomplete exchange makes no tool step available for commit
