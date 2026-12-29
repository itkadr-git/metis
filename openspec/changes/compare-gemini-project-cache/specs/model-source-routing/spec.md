## ADDED Requirements

### Requirement: Gemini conversations and selected accounts are separate local observations

Internal Gemini dispatch SHALL use an opaque conversation reference scoped to the explicit session, client key, access restrictions, project source and exact model mapping. It MUST NOT forward local session identifiers to generateContent or log them verbatim. It SHALL record a validated lease's available local account reference and selection reason under existing protected route visibility rules. Neither identity SHALL imply provider cache usage.

#### Scenario: Identical clients use different projects

- **WHEN** the same key and model send matching continuations to two projects, with absent or identical client headers
- **THEN** each project's turns share one local conversation reference distinct from the other project's reference
- **AND** the existing reports count both conversations before and after the hourly fold

#### Scenario: Refusal before lease validation

- **WHEN** a request fails before a current Gemini lease has been validated
- **THEN** the log contains no inferred provider account reference or route reason
