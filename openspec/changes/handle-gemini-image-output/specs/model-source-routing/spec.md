## ADDED Requirements

### Requirement: Gemini image operations require independent verification

Internal Gemini generation and single-image editing SHALL each require an explicit mapping and separate current evidence for the approved grant, catalog observation, key access and model. Only an explicit warmup with a verified result SHALL provide evidence. A successful edit probe MUST show the requested change. Neither operation SHALL confer reading, preview or other output capabilities. Public connector scope MUST remain closed.

#### Scenario: An operation is checked on one mapping

- **WHEN** generation or editing succeeds on its fixed synthetic check
- **THEN** only that operation becomes available on the checked scope and discovery itself performs no generation
- **AND** a missing, expired, wrong or revoked check withholds ordinary dispatch before provider I/O

#### Scenario: Unsupported intent

- **WHEN** a caller requests masks, multiple outputs, partial frames, an invalid original or an unapproved operation
- **THEN** the adapter refuses locally before reserving usage or contacting the provider

### Requirement: Gemini delivers one verified final raster

The image adapter SHALL send one prompt and, for editing, one verified original. It SHALL preserve the bytes of a single complete visible PNG, JPEG or WebP, reporting the detected format. Output MUST wait for STOP, clean EOF, bounded off-loop decoding, settlement and current authorization. It MUST omit thoughts, signatures, provider links and diagnostics. Ordinary text turns MUST continue to reject image output.

#### Scenario: Generated and edited files in JSON or SSE

- **WHEN** an authorized image attempt returns one visible file and final usage
- **THEN** the Images translation receives one confirmed result, preserving bytes and final counters without a second debit
- **AND** a fragmented stream or a private thought image never supplies a preview

#### Scenario: A file cannot be published

- **WHEN** a response is truncated, blocked, malformed, contains multiple results, loses permission, fails settlement or reports an error after STOP
- **THEN** delivery fails once without any image bytes or automatic retry and the claim is released
- **AND** a completed provider charge with final usage survives a subsequent local raster validation failure
