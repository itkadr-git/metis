## ADDED Requirements

### Requirement: Terminal events are recognized from the header or the payload alone

The serving relay SHALL treat an event as terminal when its SSE `event:`
header names a terminal type or when its payload declares one alone: a
payload `type` matching a terminal type, or a typeless payload carrying an
`error` object (the `error` terminal, as the public wrapper classifies it). A
stream whose terminal is framed without the header SHALL NOT be reported as
truncated.

#### Scenario: A payload-only terminal completes the relay

- **GIVEN** an SSE 200 whose `response.completed` event is framed without an
  `event:` header
- **WHEN** the relay is consumed
- **THEN** the event is relayed with its usage intact and no truncation error
  is raised

#### Scenario: A typeless error record is the error terminal

- **GIVEN** a stream ending with a typeless `data:` record carrying an
  `error` object
- **WHEN** the relay is consumed
- **THEN** the record is relayed and no truncation error is raised

#### Scenario: A payload-only non-terminal type does not complete

- **GIVEN** a stream whose only event is a headerless
  `response.output_text.delta`
- **WHEN** the relay ends
- **THEN** the truncation failure is raised as before

### Requirement: The relay stops reading at the first terminal

Once a terminal event has been relayed, the relay SHALL NOT read further:
bytes after the first terminal are never consumed, so nothing after the
answer can keep the connection or the generator alive, and a failure planted
in a post-terminal chunk never surfaces.

#### Scenario: Bytes after the first terminal are never read

- **GIVEN** an SSE 200 whose chunks contain a terminal event followed by a
  further chunk whose read would raise
- **WHEN** the relay is consumed
- **THEN** only the terminal event is relayed and the trailing error never
  surfaces
