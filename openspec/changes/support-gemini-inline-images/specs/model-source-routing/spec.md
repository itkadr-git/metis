# Spec Delta

## ADDED Requirements

### Requirement: Gemini input images are verified and scoped

The internal Gemini adapter SHALL allow inline user images only for the selected enabled vision mapping. It SHALL preserve ordered text and image parts as native contents, keep verified PNG, JPEG and WebP bytes exact and convert GIF frame zero to PNG. It MUST bound decoding off the event loop, reject unsupported references locally and keep image data out of traces and errors.

#### Scenario: History and replacement

- **WHEN** a caller supplies a labeled image, replays that history and later appends another image
- **THEN** the first image is preserved on replay and the newer image appears in its own position in JSON and streaming requests
- **AND** replacing the image preceding a signed tool step invalidates that replay

#### Scenario: Unavailable capability or invalid media

- **WHEN** the vision mapping is missing, disabled or changed during preparation, or a file is malformed, remote or over budget
- **THEN** preparation refuses the request before provider contact and returns a safe validation error
- **AND** the next valid request can proceed
