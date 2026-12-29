## ADDED Requirements

### Requirement: Masked edits validate both rasters before dispatch

The multipart and Codex JSON edit routes SHALL validate the first source as a decodable still PNG, JPEG or WebP and the mask as a decodable still PNG. Both PNGs SHALL have a complete end chunk with its checksum. Validation MUST run off the event loop within the shared image worker budget and a limit of 16,777,216 pixels per raster, before quota reservation or model dispatch.

#### Scenario: An incomplete source still has readable dimensions

- **WHEN** a streaming or non-streaming masked edit supplies a damaged first source with a recognizable header
- **THEN** the route returns HTTP 400 `invalid_request_error` with `param=image`, without forwarding the edit or reserving quota

#### Scenario: Mask pixels are readable but the end chunk is damaged

- **WHEN** a streaming or non-streaming edit includes a PNG mask whose final checksum is incomplete or invalid
- **THEN** the route returns HTTP 400 `invalid_request_error` with `param=mask`, without forwarding the edit or reserving quota

#### Scenario: A valid pair follows a rejected edit

- **WHEN** the caller submits a valid pair after a local rejection
- **THEN** the route forwards the original bytes once with the original transparency and charges only for that accepted edit
