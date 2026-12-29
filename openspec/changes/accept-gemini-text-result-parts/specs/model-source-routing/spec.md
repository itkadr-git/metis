# Spec Delta

## ADDED Requirements

### Requirement: Gemini tool results preserve effective client text

Gemini replay SHALL accept a string or an explicit array of up to 4096 exact `input_text` parts per function result. It SHALL concatenate text in order without separators, including an empty array as empty text. The effective text SHALL participate in later history checks. Other shapes MUST fail locally without losing any part silently or weakening ownership, ordering or history limits.

#### Scenario: Equivalent result on a later turn

- **WHEN** a client returns parallel results as text parts in reverse call order and later echoes equivalent strings
- **THEN** native results keep the original call order, exact text and signatures, and both encodings give the same continuation
- **AND** changing the effective text invalidates the later signed step

#### Scenario: Unsupported part in a result

- **WHEN** a result is absent, malformed, contains media or extra fields, or exceeds the part or byte budget
- **THEN** the request fails before provider I/O or quota reservation and does not invalidate a valid prior step
