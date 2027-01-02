## ADDED Requirements

### Requirement: Gemini Web delivers a single confirmed generated image

The internal web image exchange SHALL require current authorization for the selected profile, exact model and requested operation. It SHALL use a fresh chat and a single prompt, with one validated original for an edit. It MUST bound reads, close the source and verify final candidate and image ownership before requesting media. It MUST NOT expose search results, previews, private identifiers, driver errors or inferred usage.

#### Scenario: An image is generated or edited

- **WHEN** one generated image belongs to the confirmed final reply and the bounded media read, raster validation, settlement and access checks succeed
- **THEN** JSON and streamed Images delivery preserve the original result bytes and report the detected PNG, JPEG or WebP format
- **AND** streaming emits one operation-specific completion followed by one terminator

#### Scenario: The final result cannot be confirmed

- **WHEN** the original is invalid, an edit returns the original bytes, ownership changes, output is ambiguous or incomplete, a deadline expires, the raster is corrupt, access is revoked or settlement fails
- **THEN** the caller receives a sanitized failure before image delivery, without automatic replay
- **AND** cancellation releases the owned stream while the prepared client remains under its owner's control
