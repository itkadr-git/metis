## MODIFIED Requirements

### Requirement: Image generation streaming uses canonical OpenAI Images events

For streaming generation and edits on `/v1/images/*` and `/backend-api/codex/images/*`, the system SHALL translate Responses events into Images SSE. It MUST emit previews immediately, emit final images only on `response.completed`, and attach usage only to the last result. It MUST suppress Responses-only events and retain structured HTTP errors before the first upstream chunk.

#### Scenario: Partial images are forwarded with stable field names

- **WHEN** the upstream stream emits `response.image_generation_call.partial_image` with `partial_image_b64` and `partial_image_index`
- **THEN** the client receives `image_generation.partial_image` or `image_edit.partial_image` with `b64_json`, the same index and the upstream `size`, `quality`, `background` and `output_format`
- **AND** the client can decode the preview while the provider is still generating the final result

#### Scenario: Final image completes the stream

- **WHEN** one or more successful `image_generation_call` items arrive in `response.output_item.done`, followed by `response.completed`
- **THEN** the client receives `image_generation.completed` or `image_edit.completed` for each result in arrival order with `b64_json`, `revised_prompt`, `size`, `quality`, `background` and `output_format` when supplied
- **AND** a trailing output copy does not duplicate the image or its usage and the client receives one `[DONE]`

#### Scenario: The final result is in the completion event only

- **WHEN** the provider supplies a result only inside `response.completed.output`
- **THEN** the adapter returns that image and the same usage information as for a separate item

#### Scenario: Upstream image generation failure becomes a single error event

- **WHEN** the upstream sends `response.failed`, an incomplete or failed image, or a proxy failure after the stream opens
- **THEN** the client receives a single `error` event using an OpenAI error envelope followed by `[DONE]`
- **AND** the adapter discards provisional results and retains any reported image usage

#### Scenario: A frame contains unreadable image data

- **WHEN** a provider supplies invalid base64, a truncated raster or an oversized frame
- **THEN** the adapter suppresses a broken preview, rejects an invalid final image with an error, and preserves usage from the terminal event
- **AND** valid PNG, JPEG and WebP frames keep the original bytes with the detected format

#### Scenario: An upstream stream supplies too many provisional images

- **WHEN** more than 16 distinct images or more than 64 MiB of encoded results would be buffered
- **THEN** the adapter discards the provisional files, emits an error and retains reported usage

#### Scenario: The connection closes before confirmation

- **WHEN** the stream ends before `response.completed`, including after `response.output_item.done`
- **THEN** the adapter terminates the stream with an error and `[DONE]` without presenting a preview or a pending result as a completed file
