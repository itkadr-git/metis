## ADDED Requirements

### Requirement: Image request cleanup follows the transport lifetime

After priming an Images request the route MUST close its owned upstream iterator and release the account lease on transport exit, including when a write fails or the body never starts. It SHALL settle the key reservation once from captured image usage, releasing it if none arrived. A client disconnect MUST NOT cause another generation or an account health penalty.

#### Scenario: Departure during headers or a preview

- **WHEN** a streaming generation or edit loses its client during the response start or preview send
- **THEN** the underlying stream is closed and the account slot is free when the request exits
- **AND** tracked settlement releases the reservation once if usage has not arrived

#### Scenario: Departure after confirmed usage

- **WHEN** a write fails after the provider reports image usage in a terminal response
- **THEN** the reported usage is settled once, even if the client did not receive the final image

#### Scenario: Settlement precedes the final stream marker

- **WHEN** a generation or edit using the Responses adapter reaches `[DONE]` after success or error
- **THEN** the route MUST close the upstream, free the account slot and register tracked settlement before sending the marker
- **AND** a disconnect during that write MUST NOT trigger a second settlement

#### Scenario: Collection is cancelled

- **WHEN** a non-streaming Images request using the Responses adapter is cancelled after its first event
- **THEN** the upstream is closed and the same settlement policy applies before cancellation propagates

#### Scenario: Cancellation repeats while closing

- **WHEN** further cancellations arrive during owned cleanup
- **THEN** cleanup completes without duplicate settlement or loss of the original cancellation

### Requirement: Operators can distinguish unconfirmed image results

Each Images attempt MUST persist the effective public model on the first log insert. A disconnect before provider confirmation or an upstream EOF MUST preserve the interruption reason and show a localized prompt to check the result and usage before retrying. Log write failure MUST NOT trigger another generation or interfere with reservation cleanup.

#### Scenario: An image request ends before confirmation

- **WHEN** a client leaves during a native image POST or a Responses request before its terminal event
- **THEN** the request log shows the public model, `cancelled` and `client_disconnected`
- **AND** the row and dialog identify the image outcome as unknown without changing the original error or usage

#### Scenario: A provider stream ends early

- **WHEN** the adapter records `stream_incomplete` due to EOF before the terminal event, including EOF before the first frame
- **THEN** the log remains an error with the same reconciliation guidance
- **AND** ordinary text interruptions, confirmed images and explicit rejections do not get that guidance

#### Scenario: Saving the request log fails

- **WHEN** persisting the attempt fails after the provider has received the image request
- **THEN** the failure is observable in operational logs and there is no automatic new image request
- **AND** the slot is released and reservation settlement still has exactly one owner
