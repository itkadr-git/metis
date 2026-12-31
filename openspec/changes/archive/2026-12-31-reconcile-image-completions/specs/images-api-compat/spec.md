## ADDED Requirements

### Requirement: Responses-backed image results reconcile provisional and terminal copies

The Images JSON collector and SSE translator SHALL reconcile image items by stable ID or, when one ID is absent, by unambiguous output position. A terminal copy omitting the result SHALL retain its matching completed file. The adapter MUST deliver each confirmed image once, preserve the existing result order and size limits, and capture terminal image usage once.

#### Scenario: An image ID appears on only one copy

- **WHEN** generation or editing supplies a completed image in an indexed item and a terminal copy at the same position with the ID present on only one copy
- **THEN** the client gets one decodable final image with the actual file format and one usage report
- **AND** separate identified results at different positions remain distinct even if their bytes match

#### Scenario: The terminal copy contains only metadata

- **WHEN** the successful terminal output includes a matching image entry with a revised prompt but omits the result field
- **THEN** both JSON and SSE retain the earlier completed image and apply the revised prompt

### Requirement: Contradictory image completions fail without replay

A failed or incomplete image item, a missing terminal response object, incompatible identities for one slot, or conflicting encoded files for one image MUST prevent final image delivery. The Responses adapter SHALL retain reported usage and MUST NOT issue a second model request. The JSON client SHALL receive the existing structured error, and the SSE client SHALL receive one error followed by one completion marker.

#### Scenario: The terminal result disagrees with a provisional item

- **WHEN** an earlier image failed or the terminal copy replaces a completed file with different bytes, a null result or a different explicit ID at the same index
- **THEN** no provisional result is published and any reported usage is settled once

#### Scenario: A later event moves an identified image

- **WHEN** a provider assigns the same image ID two different explicit positions
- **THEN** the adapter rejects the conflicting positions before delivering any final image

#### Scenario: Termination after a reported error

- **WHEN** an image failure precedes a bare end marker or a terminal failure precedes transport shutdown
- **THEN** the client receives the reported error code and settlement keeps any reported image usage

#### Scenario: A new terminal image may be a copy of an unindexed item

- **WHEN** an unindexed item remains unmatched and either it or a new terminal image lacks a stable ID
- **THEN** the adapter rejects the ambiguous result instead of emitting two files or merging by file content

#### Scenario: A completion lacks its response

- **WHEN** a provider sends an image item and a completion without a response object
- **THEN** both clients see an error instead of the provisional image
