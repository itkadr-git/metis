## ADDED Requirements

### Requirement: Gemini Web media reads stay with the approved session

When no explicit media reader is supplied, Gemini Web image delivery SHALL require a compatible prepared streaming transport before generation and use only that same authorized transport for the confirmed image. It MUST verify HTTPS, disable automatic retries and redirects, bound response buffering and close each transfer without closing the session. A failed transfer MUST NOT expose media locations, response bodies or transport diagnostics to the consumer.

#### Scenario: An approved turn returns a complete image

- **WHEN** a confirmed generated image points to an HTTPS resource on `lh3.googleusercontent.com`
- **THEN** the built-in reader SHALL check access before each GET and follow at most five distinct same-origin text pointers of at most 8192 bytes each
- **AND** it SHALL pass only a complete, bounded binary result through the existing raster, settlement and delivery checks

#### Scenario: A location or transfer is invalid

- **WHEN** a resource redirects, points outside the approved origin, repeats a location, exceeds a limit, returns ambiguous framing or fails before clean completion
- **THEN** the reader MUST reject the exchange without following an unsafe location, retrying generation, settling success or emitting image data

#### Scenario: An in-progress download loses authorization or is cancelled

- **WHEN** access or session ownership changes before the next request or delivery, or the consumer cancels a download
- **THEN** the exchange MUST release its active transfer, withhold the image and make no further media request
