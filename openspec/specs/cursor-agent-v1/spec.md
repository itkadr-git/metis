## Purpose

Define the isolated Cursor Agent v1 Connect contract used by subscription serving.

## Requirements

### Requirement: Connect frames are bounded and decoded incrementally

The Cursor Agent v1 codec SHALL use a one-byte flags field, a four-byte big-endian payload length and a maximum 16 MiB payload. It SHALL accept arbitrary input fragmentation and multiple frames per input chunk, reject reserved flags and lengths above the cap, and reject input after EndStream. Gzip payloads SHALL also be limited to 16 MiB after decompression.

#### Scenario: Fragmented and coalesced frames preserve payloads

- **WHEN** one frame arrives byte by byte or several frames arrive in one chunk
- **THEN** the decoder returns each complete payload once with its flags

#### Scenario: Oversized or compressed-expanding input fails closed

- **WHEN** a declared payload or its decompressed form exceeds 16 MiB
- **THEN** the codec rejects it without allocating the declared payload

### Requirement: Stream completion is explicit and credential-safe

A complete Cursor Agent v1 stream SHALL contain EndStream and no partial trailing frame. Terminal JSON errors SHALL expose only an allowlisted protocol code and a fixed public message; upstream text SHALL be discarded.

#### Scenario: Terminal error does not echo upstream text

- **WHEN** EndStream carries an allowlisted error code and text containing a credential
- **THEN** the error exposes the code and fixed message without that text

#### Scenario: Truncated or post-terminal input is rejected

- **WHEN** the stream finishes without EndStream, has a partial frame, or carries bytes after EndStream
- **THEN** the codec raises a fixed protocol error
