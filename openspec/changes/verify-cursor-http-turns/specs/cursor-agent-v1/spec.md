## ADDED Requirements

### Requirement: Cursor HTTP tool continuations preserve the caller transcript

Both HTTP Responses routes SHALL build a new Cursor Run from the supplied history and preserve instructions, declared function schemas, call IDs, names, arguments and results. A terminal `function_call_output` SHALL keep the originating user turn in its original position and use a fixed continuation action. A new trailing user message SHALL be the action exactly once. Invalid result associations SHALL fail before reservation and dispatch.

#### Scenario: The caller returns only the result after a tool call

- **WHEN** a caller supplies the prior conversation, a user request, the returned function call and its matching output as the last item
- **THEN** the Run history contains the request, call and result in that order and the action asks to continue using the results without replaying the request

#### Scenario: Two keys use the same prompt and call ID

- **WHEN** two assigned keys supply the same prompt and call ID with distinct results and optional follow-up text
- **THEN** each Run receives only its own transcript and any trailing user text is its sole action
- **AND** usage and logs are attributed separately to each key

#### Scenario: An output is missing, unmatched or repeated

- **WHEN** the supplied calls and outputs do not match one to one by call ID in the transcript
- **THEN** the HTTP route returns a client error without reserving quota or opening a Run

### Requirement: Cursor HTTP cancellation releases the active turn

A disconnected Cursor HTTP request SHALL release its active ownership and source capacity, settle the reservation once and record a cancellation. A later request SHALL be independent of late frames from the cancelled Run.

#### Scenario: The caller disconnects during opening or after text

- **WHEN** the client disconnects while opening the upstream stream or after receiving the first delta
- **THEN** the pending open is cancelled or the active stream closes, and another request can use that account
- **AND** late events cannot complete the cancelled response or change its settlement
