## ADDED Requirements

### Requirement: Grok tool choices survive capability filtering

Both Grok HTTP Responses routes SHALL preserve `tool_choice: none` on the wire, even if filtering drops all tool definitions. Forced choices and allowed sets MUST remain restricted to effective declared tools. An impossible choice MUST return `400 grok_tool_choice_unavailable` with `param: tool_choice` before source admission, reservation or account selection. Filtering MUST NOT add search tools based on an unknown plan.

#### Scenario: An unsupported search declaration is removed

- **WHEN** a caller disables tool execution and all declared tools are unsupported
- **THEN** the gateway omits the unsupported tools, parallel-call flag and associated includes while retaining the prohibition

#### Scenario: The permitted subset is empty

- **WHEN** the selected function is missing or filtering removes the last permitted choice
- **THEN** the request fails locally without invoking an alternate tool or exposing submitted data

#### Scenario: A provider returns a call despite the prohibition

- **WHEN** a disabled tool is invoked in a provider item, argument event or terminal output
- **THEN** the gateway rejects the exchange without forwarding the call or charging a successful turn

### Requirement: Grok tool change diagnostics preserve conversation identity

Grok SHALL distinguish unchanged, reordered and changed effective tool declarations within a scoped conversation. Only a successful turn may establish a comparison baseline. Diagnostic events MUST omit client and account identifiers, cache keys, tool and instruction content. An observation MUST NOT change wire order, select an account or override provider cache counters.

#### Scenario: The client changes a function schema between turns

- **WHEN** an authenticated conversation repeats a declaration, changes only field order, then changes a parameter type
- **THEN** diagnostics distinguish the three changes while the same conversation keeps its isolated cache key
