# Spec Delta

## ADDED Requirements

### Requirement: Gemini API calls require explicit project authority

The internal Gemini API transport SHALL require a separately approved API project, a current scoped Gemini owner, a confirmed native model and an authorized egress route. It MUST check the exact model and generation method on the fixed Google service before sending contents, revalidate access after lookup, forbid redirects and never infer API payment authority from a subscription. Errors MUST keep credentials, project, upstream diagnostics and request data private.

#### Scenario: Authorization changes during model lookup

- **WHEN** a caller loses the selected grant, account, model, project, key or source access during lookup
- **THEN** generation is refused before sending the conversation and the exclusive claim is released

#### Scenario: Project cannot use the model

- **WHEN** the project is missing or unapproved, or the model lookup is denied, mismatched or lacks generation support
- **THEN** the caller receives a distinct safe reason and the transport sends no generation request

### Requirement: Gemini transport shares one bounded outcome

The internal adapter SHALL use the prepared request's delivery mode for one generation attempt. It MUST bound the exchange and validate media type, encoding, framing and size. JSON and SSE MUST share the projection, including the final usage. A malformed or interrupted stream, denial or access loss before finalization MUST prevent success and tool issuance. Any exit, including cancellation or a consumer leaving before the first event, SHALL release the response and claim.

#### Scenario: Stream ends after a provider failure

- **WHEN** valid text and STOP precede an error or broken frame in HTTP 200
- **THEN** exactly one failed terminal is delivered, collection raises its equivalent error and no function step is available

#### Scenario: Valid project and bounded response

- **WHEN** a current project and grant use a confirmed model and generation finishes normally
- **THEN** the caller receives the projected output with the public model and final measured usage
- **AND** the internal transport leaves publication of signed steps to the settlement owner
