## ADDED Requirements

### Requirement: Cursor HTTP requests open with one owned Run

The Cursor HTTP adapter SHALL validate ownership, frame the Run and supply it as the initial bidirectional request body before waiting for response headers. The receiver SHALL retain that generation for follow-up writes and SHALL NOT send another Run on that stream.

#### Scenario: The peer reads Run before replying
- **WHEN** a Cursor peer waits for the full initial Connect frame before sending HTTP/2 response headers
- **THEN** the peer receives one Run containing the current model, conversation and action
- **AND** the client can answer a context request on that stream and deliver the completed response with its usage

#### Scenario: Headers arrive immediately
- **WHEN** the peer replies to the opening headers before processing the upload
- **THEN** the stream SHALL still carry exactly one Run followed by the required protocol replies

#### Scenario: The selected grant changes during endpoint discovery
- **WHEN** the selected account loses its model grant or the turn loses its claim during server discovery
- **THEN** the adapter SHALL refuse the attempt before handing the Run body to the native transport

#### Scenario: Opening fails or is cancelled
- **WHEN** an owned open is refused or cancelled before a stream is handed off
- **THEN** the service SHALL clean up the attempt and its claim without replaying the Run or releasing another generation
