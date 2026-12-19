## ADDED Requirements

### Requirement: Hosted computer screenshots are bounded for replay

During compact preparation and WebSocket `response.create` preparation, the service SHALL replace an already-observed `computer_screenshot` data URL inside `computer_call_output` with a bounded schema-valid image placeholder. It SHALL preserve the output item type, `call_id`, and call/output pairing. The transformation SHALL apply to historical and recent hosted tool outputs and SHALL NOT elide current user-supplied images.

#### Scenario: Compact contains an oversized hosted screenshot

- **WHEN** compact input contains a `computer_call_output` with an oversized `computer_screenshot` data URL
- **THEN** the screenshot is replaced by a bounded image placeholder
- **AND** compact preparation does not fail solely because of the original image bytes
- **AND** the computer call and output remain paired by `call_id`

#### Scenario: Recent hosted screenshot exceeds the WebSocket budget

- **WHEN** a response.create request contains a recent hosted screenshot that exceeds the upstream wire budget
- **THEN** the screenshot is replaced by a bounded image placeholder before the size guard
- **AND** a current user `input_image` elsewhere in the request remains unchanged
