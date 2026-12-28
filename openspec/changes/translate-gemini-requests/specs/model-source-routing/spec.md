# Spec Delta

## ADDED Requirements

### Requirement: Gemini requests preserve normalized text and signed history

For native and v1 Responses the internal adapter SHALL prepare a bounded generateContent body with effective instructions, ordered user and model text and verified signed steps. JSON and SSE SHALL use the same body. The body MUST exclude client routing, credential and project metadata. Unrepresentable content and late instruction edits visible in normalized input MUST fail before transport.

#### Scenario: An ordinary answer precedes a signed step

- **WHEN** a caller supplies earlier user and assistant messages, a new question and a completed tool exchange
- **THEN** the native contents preserve the conversation and the exact signed parts and paired results in order
- **AND** changing the instructions or preceding text invalidates the signed exchange

#### Scenario: Controls and metadata

- **WHEN** a normalized request carries generation controls, client metadata and a cache routing key
- **THEN** supported controls are encoded in generationConfig and the client metadata and routing key stay local

### Requirement: Gemini function selection matches issued declarations

The adapter SHALL group functions in `tools[].functionDeclarations`, preserve ordered object schemas as `parametersJsonSchema` and enforce automatic, disabled, required and named selection on the new step. It MUST reject missing or duplicate names, undeclared selections, strict enforcement and malformed declarations before forwarding.

#### Scenario: Named selection on one step only

- **WHEN** a caller forces a declared function
- **THEN** only that name is allowed in ANY mode and a successful terminal without that call is rejected
- **AND** a later request can disable new calls while replaying the previously validated step
