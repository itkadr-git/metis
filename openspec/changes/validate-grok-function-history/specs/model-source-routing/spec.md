## ADDED Requirements

### Requirement: Grok stateless tool history uses exact call identifiers

For JSON and SSE on both HTTP Responses routes, Grok SHALL validate normalized `function_call` and `function_call_output` items by exact nonblank `call_id` within each submitted history. Each call MUST have one later result. The gateway SHALL preserve chronological input, string or list results, instructions and function declarations through source projection. Model access and continuity checks precede pairing.

#### Scenario: Two parallel calls return in reverse order

- **GIVEN** a client sends prior messages and two function calls A and B
- **WHEN** B's result is supplied before A's result, with IDs distinct from the output item IDs
- **THEN** the provider receives both pairs in the supplied order with their original identifiers, arguments and results
- **AND** the client gets one final response, with one upstream attempt and one usage settlement for that turn

#### Scenario: Invalid or ambiguous history

- **WHEN** an output has an unknown, missing, blank, non-string, repeated or forward-referenced ID, a call ID is repeated, or a call lacks its output
- **THEN** the gateway returns `400 invalid_tool_call_history` with type `invalid_request_error` and an input field reference before admission, reservation or account selection
- **AND** the error omits submitted IDs and content, including when a key enforces Grok or the input came from converted messages

#### Scenario: Remote conversation state

- **WHEN** a caller supplies a remote `conversation` reference for a Grok model
- **THEN** the gateway returns `400 model_source_continuity_unsupported` before dispatch and requests full conversation input

#### Scenario: Per-source overrides preserve the validated history

- **WHEN** Grok model overrides attempt to replace input, instructions, tool choices, function declarations or parallel-call settings, or inject messages or continuity references
- **THEN** the submitted normalized history and tool configuration govern the exchange, including omitted fields
- **AND** other source options still merge according to normal source policy

### Requirement: Grok streams expose completed function calls exactly once

Grok SSE SHALL expose an identified, completed function call through one `response.output_item.added` and one `response.output_item.done` before the final response, including when a provider only sends the completed item or completed response. Existing argument events and interleaving MUST retain their original associations. The adapter MUST NOT start a tool from an incomplete or failed response, generate a call identifier or retry the request.

#### Scenario: An upstream omits a function lifecycle boundary

- **WHEN** a provider sends a complete function call only at item completion or in `response.completed`
- **THEN** the client sees the missing item boundaries with matching index, item ID, call ID, name and arguments, followed by one final answer

#### Scenario: The source already streamed its calls

- **WHEN** two functions were already streamed with their argument deltas and final items
- **THEN** the final output does not replay either function or duplicate any deltas

#### Scenario: An argument fragment lacks a usable stream identity

- **WHEN** a provider identifies an argument event only by output index or only by item ID
- **THEN** a previously opened function supplies the matching stream identity for that event
- **AND** unbound or contradictory argument fragments are withheld; after a gap, affected calls resume with complete arguments, never a partial suffix

#### Scenario: An incomplete or failed response contains a function

- **WHEN** a terminal reports failure or incomplete generation with a function in its output
- **THEN** the gateway does not synthesize a call from that terminal
