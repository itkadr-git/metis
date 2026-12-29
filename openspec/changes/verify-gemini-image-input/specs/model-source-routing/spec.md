## ADDED Requirements

### Requirement: Gemini image reading requires scoped verification

The internal project catalog SHALL distinguish image input, generation, editing and partial frames. Enabling vision SHALL permit an explicit label check only. Ordinary project image inputs and discovery SHALL require the same current successful check for the approved owner grant, catalog observation, source, public and native model, key and access scope. Checks MUST be bounded in count and time. Text delivery and vision MUST NOT imply image output or previews.

#### Scenario: Explicit check and subsequent discovery

- **WHEN** an authorized caller explicitly checks an enabled vision mapping
- **THEN** the adapter sends one synthetic image through the normal project path, with the expected label only in its pixels
- **AND** only a completed, settled and currently authorized response with the exact visible label enables ordinary image input for that scope
- **AND** the attempt is logged as warmup and excluded from normal prefix observations

#### Scenario: No applicable evidence

- **WHEN** the check is absent, expired, superseded, unsuccessful or for a different scope
- **THEN** discovery withholds image input and ordinary image dispatch is refused before provider I/O while authorized text remains usable
- **AND** a configured restriction or an unavailable output operation has an explicit local reason

#### Scenario: Late failure or revocation

- **WHEN** the response ends in an error after a matching label, fails settlement or loses access before publication
- **THEN** no verification is published and no attempt is silently repeated
- **AND** the ordinary accounting rules still apply, including charges for a completed but incorrect label
