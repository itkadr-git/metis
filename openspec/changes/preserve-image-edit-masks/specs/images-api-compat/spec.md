## MODIFIED Requirements

### Requirement: OpenAI-compatible image edit endpoint

`POST /v1/images/edits` SHALL accept multipart `image` or `image[]` files, an optional `mask`, `model`, `prompt`, `n`, `size`, `quality`, `background`, `output_format`, `output_compression`, `moderation`, `partial_images`, `stream` and `user`. It MUST enforce the same model and parameter rules as `/v1/images/generations`. It MUST preserve the order of the source images and handle the mask separately.

#### Scenario: Compatible image edit request returns a JSON envelope

- **WHEN** a client sends multipart `POST /v1/images/edits` with at least one `image` file part, `model=gpt-image-2`, and a non-empty `prompt`
- **THEN** the service returns 200 with a JSON body of shape `{created, data: [{b64_json, revised_prompt}], output_format, usage}`

#### Scenario: Unsupported variations endpoint is rejected

- **WHEN** a client sends `POST /v1/images/variations`
- **THEN** the service returns 404 with OpenAI `not_found_error` and a message indicating that variations are not supported

### Requirement: Image generation is implemented as a Responses tool adapter

The system SHALL implement `/v1/images/generations` and `/v1/images/edits` through one forced `image_generation` tool call on an internal Responses request. It MUST reuse proxy account selection, session affinity, retries and authentication and MUST NOT introduce a ChatGPT-to-API-key token exchange for Images.

#### Scenario: Internal Responses call uses existing routing

- **WHEN** any `/v1/images/*` request is processed
- **THEN** account selection, sticky-session affinity, API-key validation, and request budgeting use the same code paths as `/v1/responses`

#### Scenario: Multipart edits become input_image content

- **WHEN** an edit request includes `image` and optional `mask` multipart parts
- **THEN** each source image is encoded as an `input_image` data URL in order and the optional mask is sent once in `tools[0].input_image_mask.image_url`
- **AND** the adapter preserves the user's prompt exactly

## ADDED Requirements

### Requirement: Regional edits preserve the supplied alpha mask

The system SHALL preserve the mask bytes, applying transparent pixels to the first image as the edit region. It MUST use `mask.image_url` for native JSON dispatch and `input_image_mask.image_url` on the Responses tool for streaming and compatible edits. It MUST NOT append the mask as a reference, change the prompt, invert alpha, or replay a rejected edit without the mask.

#### Scenario: The caller edits part of the first image

- **WHEN** a multipart or Codex JSON edit includes a PNG mask and reference images
- **THEN** source order, alpha and prompt survive dispatch on the selected transport with one usage settlement

#### Scenario: A mask cannot be used

- **WHEN** a Codex mask is not an inline PNG `image_url` object or either route receives an unreadable mask, a mask without transparency or a mask with dimensions different from the first source
- **THEN** the route returns a safe HTTP 400 `invalid_request_error` with `param=mask` before reservation and model dispatch

#### Scenario: The provider rejects a mask

- **WHEN** the selected provider refuses the masked request
- **THEN** the error reaches the caller and the proxy never retries an unmasked edit

#### Scenario: An edit is traced or an upstream error echoes image data

- **WHEN** a masked request enables diagnostic tracing or the provider echoes an inline image data URL in an HTTP error message or a failed response event
- **THEN** request traces, error logs and the saved request error MUST omit the image data while preserving the rejection code
