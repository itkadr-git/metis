## ADDED Requirements

### Requirement: JSON image results are readable and accurately labeled

Before returning a successful non-streaming generation or edit, both image adapters MUST validate every result as a complete still PNG, JPEG or WebP under bounded off-loop decoding. They MUST return the detected top-level `output_format` and preserve the encoded image bytes. An unreadable or incomplete result MUST fail without another generation or loss of provider-reported usage.

#### Scenario: The declared format differs from the file

- **WHEN** a provider returns a valid image with a missing or incorrect format label
- **THEN** the JSON response reports the actual format, preserving the original image, revised prompt and usage
- **AND** native item identifiers survive the correction

#### Scenario: The provider returns a broken file

- **WHEN** the provider returns non-image bytes, invalid base64, a truncated raster or an incomplete image item
- **THEN** the proxy returns an HTTP 502 error without image data and sets `x-should-retry: false`
- **AND** settlement uses reported image usage exactly once, including if native validation is cancelled

#### Scenario: Bounded collection

- **WHEN** more than 16 image items or 64 MiB of encoded image results would accumulate before confirmation
- **THEN** the adapter discards the pending results and returns a bounded error while retaining final usage
- **AND** a valid native response larger than the SSE event limit remains supported up to the native body limit

#### Scenario: An unsupported request is rejected locally

- **WHEN** a client requests transparent JPEG or `n=2` on either route family
- **THEN** the client receives HTTP 400 with the offending parameter before dispatch or quota reservation
