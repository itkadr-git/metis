# images-api-compat Specification

## Purpose
Define the OpenAI-compatible Images API adapter that exposes public `gpt-image-*`
requests while routing through the existing Responses `image_generation` tool
pipeline.

## Requirements

### Requirement: OpenAI-compatible image generation endpoint

`POST /v1/images/generations` SHALL accept the OpenAI Images fields `model`, `prompt`, `n`, `size`, `quality`, `background`, `output_format`, `output_compression`, `moderation`, `partial_images`, `stream` and `user`. The model MUST start with `gpt-image-` and default to the fixed, non-configurable `gpt-image-2` (`DEFAULT_PUBLIC_IMAGE_MODEL` in `app/core/openai/images.py`). The endpoint MUST NOT expose the internal Responses host model.

#### Scenario: Compatible image generation request returns a JSON envelope

- **WHEN** a client sends `POST /v1/images/generations` with `model=gpt-image-2`, a non-empty `prompt`, and no `stream`
- **THEN** the service returns 200 with a JSON body of shape `{created, data: [{b64_json, revised_prompt}], output_format, usage}` containing exactly one entry

#### Scenario: Unsupported model is rejected

- **WHEN** a client sends `POST /v1/images/generations` with `model` not starting with `gpt-image-`
- **THEN** the service returns 400 with OpenAI `invalid_request_error` and `param: model`

#### Scenario: Per-model parameter rules are enforced for gpt-image-2

- **WHEN** a client sends `gpt-image-2` with `input_fidelity=low|high`, or with `size` violating the gpt-image-2 size constraints (max edge ≤ 3840 px, both edges multiples of 16, ratio ≤ 3:1, total pixels in [655_360, 8_294_400])
- **THEN** the service returns 400 with OpenAI `invalid_request_error` describing the rejected parameter

#### Scenario: Per-model parameter rules are enforced for legacy gpt-image models

- **WHEN** a client sends `gpt-image-1.5`, `gpt-image-1`, or `gpt-image-1-mini` with `size` outside `{1024x1024, 1536x1024, 1024x1536, auto}`
- **THEN** the service returns 400 with OpenAI `invalid_request_error` and `param: size`

#### Scenario: Multi-image requests are rejected until upstream support arrives

- **WHEN** a client sends `/v1/images/generations` or `/v1/images/edits` with `n > 1`
- **THEN** the service returns 400 with OpenAI `invalid_request_error` and `param: n`, with a message that explains the upstream `image_generation` tool does not yet support multi-image responses
- **AND** no settings override SHALL raise the accepted request `n` above 1 until codex-lb implements client-side fan-out or upstream exposes first-class multi-image support

#### Scenario: Missing model defaults to images_default_model

- **WHEN** a client sends `/v1/images/generations` or `/v1/images/edits` without `model`
- **THEN** the service uses `gpt-image-2` as the publicly-effective model for validation, request log accounting, and the internal `image_generation` tool config
- **AND** a `CODEX_LB_IMAGES_DEFAULT_MODEL` value in the environment does not change that default (startup logs the removed-setting warning once)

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

### Requirement: Image delivery is private and inline

Images JSON and SSE success responses MUST be private, prohibit HTTP storage and vary by authorization. Image results MUST use inline bytes without forwarding provider URL fields on the result or envelope. With API key authentication enabled, requests using a disabled, deleted or expired key MUST fail before dispatch. A proxy key alone MUST NOT grant access to the operator archive.

#### Scenario: Two keys use the same provider account

- **WHEN** two valid keys request images through the same account
- **THEN** each client receives its own bytes with `Cache-Control` containing `private` and `no-store` and `Vary` containing `Authorization`
- **AND** an upstream image or download URL is omitted while the actual file, usage and diagnostic identifiers are preserved

#### Scenario: Retrieval by ID or reuse of a remote image reference

- **WHEN** another key submits an image ID as a retrieval path or a remote URL as a Codex edit input
- **THEN** the request fails without returning a prior file, registering a new generation or charging the caller

#### Scenario: Revocation and expiry apply to subsequent image requests

- **WHEN** a previously authorized proxy key is disabled, deleted or expires
- **THEN** subsequent image requests with it return HTTP 401 before upstream dispatch
- **AND** an independently authorized key can still request an image

#### Scenario: The operator archive is enabled

- **WHEN** an archive record exists for a completed image operation
- **THEN** only dashboard principals with the required conversation permission can retrieve it, even when a proxy client knows the request ID
- **AND** the archive response prohibits HTTP storage and viewing that record does not trigger a new model call

### Requirement: Transparent image output preserves settings and bytes

The system SHALL accept GPT Image 2 transparent PNG/WebP generation and editing on public and Codex-native routes. It MUST forward requested image settings and preserve returned bytes without model substitution or synthetic transparency. Transparent JPEG MUST return HTTP 400 `invalid_request_error` with `param=output_format` before upstream calls. Existing per-model validations and upstream errors MUST remain enforced.

#### Scenario: Transparent PNG or WebP reaches upstream

- **WHEN** a client requests GPT Image 2 transparent PNG or WebP generation or editing
- **THEN** the requested model, background, output format, quality, and size are forwarded unchanged
- **AND** upstream image bytes are returned unchanged in JSON or streaming responses

#### Scenario: Transparent JPEG is rejected before upstream

- **WHEN** an Images request specifies `background=transparent` and `output_format=jpeg`
- **THEN** the service returns HTTP 400 with OpenAI `invalid_request_error` and `param=output_format`
- **AND** no upstream request is opened

#### Scenario: Upstream transparency failure remains visible

- **WHEN** upstream rejects a valid transparent GPT Image 2 request
- **THEN** the existing status and error envelope are returned without substituting a model or stripping transparency settings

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

### Requirement: Responses-backed image results reconcile provisional and terminal copies

The Images JSON collector and SSE translator SHALL reconcile image items by stable ID or, when one ID is absent, by unambiguous output position. A terminal copy omitting the result SHALL retain its matching completed file. The adapter MUST deliver each confirmed image once, preserve the existing result order and size limits, and capture terminal image usage once.

#### Scenario: An image ID appears on only one copy

- **WHEN** generation or editing supplies a completed image in an indexed item and a terminal copy at the same position with the ID present on only one copy
- **THEN** the client gets one decodable final image with the actual file format and one usage report
- **AND** separate identified results at different positions remain distinct even if their bytes match

#### Scenario: The terminal copy contains only metadata

- **WHEN** the successful terminal output includes a matching image entry with a revised prompt but omits the result field
- **THEN** both JSON and SSE retain the earlier completed image and apply the revised prompt

### Requirement: Contradictory image completions fail without replay

A failed or incomplete image item, a missing terminal response object, incompatible identities for one slot, or conflicting encoded files for one image MUST prevent final image delivery. The Responses adapter SHALL retain reported usage and MUST NOT issue a second model request. The JSON client SHALL receive the existing structured error, and the SSE client SHALL receive one error followed by one completion marker.

#### Scenario: The terminal result disagrees with a provisional item

- **WHEN** an earlier image failed or the terminal copy replaces a completed file with different bytes, a null result or a different explicit ID at the same index
- **THEN** no provisional result is published and any reported usage is settled once

#### Scenario: A later event moves an identified image

- **WHEN** a provider assigns the same image ID two different explicit positions
- **THEN** the adapter rejects the conflicting positions before delivering any final image

#### Scenario: Termination after a reported error

- **WHEN** an image failure precedes a bare end marker or a terminal failure precedes transport shutdown
- **THEN** the client receives the reported error code and settlement keeps any reported image usage

#### Scenario: A new terminal image may be a copy of an unindexed item

- **WHEN** an unindexed item remains unmatched and either it or a new terminal image lacks a stable ID
- **THEN** the adapter rejects the ambiguous result instead of emitting two files or merging by file content

#### Scenario: A completion lacks its response

- **WHEN** a provider sends an image item and a completion without a response object
- **THEN** both clients see an error instead of the provisional image

### Requirement: Image routes participate in usage accounting and policy

For `/v1/images/*`, API-key model policy, scoped limits and request logs MUST use the effective public `gpt-image-*` model. A successful generation or edit MUST hand a limited key's reservation to tracked settlement exactly once using `tool_usage.image_gen`. The internal Responses stream MUST NOT own settlement. Failed or cancelled finalization MUST preserve the completed image response and transfer ownership to the tracked retrying release fallback.

#### Scenario: API key allowed-model policy blocks gpt-image-2

- **WHEN** an API key's `allowed_models` list does not include `gpt-image-2`
- **THEN** requests to `/v1/images/generations` or `/v1/images/edits` with `model=gpt-image-2` return 403 `model_not_allowed`

#### Scenario: Request log surfaces the publicly requested image model

- **WHEN** an `/v1/images/*` request completes successfully against an internal host Responses model (for example `gpt-5.5`)
- **THEN** the resulting `request_logs` row has `model` equal to the publicly requested value (for example `gpt-image-2`) so dashboards and usage views surface the user-visible model rather than the internal host model

#### Scenario: Failed image-token settlement retains tracked release ownership

- **GIVEN** a limited API key owns a reservation for a successful image generation or edit request
- **AND** the internal Responses stream receives no API-key reservation
- **AND** the image adapter captures authoritative `tool_usage.image_gen` tokens
- **WHEN** tracked finalization fails or is cancelled while the reservation remains `reserved`
- **THEN** the completed public Images JSON response or SSE completion remains available
- **AND** settlement ownership transfers to a persistence-drained fallback release task
- **AND** transient release failures keep that task tracked and retrying until release succeeds or graceful persistence drain reports timeout
- **AND** a successful fallback restores pre-reserved quota exactly once without recording `response.usage` or starting a second image settlement

### Requirement: Image request logs use image-tool token counts

For generation and edit requests translated to Responses, the proxy SHALL record the public image model and the terminal `response.tool_usage.image_gen` input, output and cached input counts in the initial request-log row for that attempt. It MUST NOT add or substitute host token counts, reasoning tokens or cache writes. This choice MUST NOT change key settlement or host latency and throughput measurements.

#### Scenario: Host usage differs or is absent

- **WHEN** a collected or streaming Images result reports image usage and the host reports different counts or omits usage
- **THEN** the row SHALL contain the reported image counts, including explicit zeroes, whether the terminal event is the first frame or follows earlier frames
- **AND** the key reservation SHALL settle only once

#### Scenario: Missing image counters

- **WHEN** a terminal response omits some or all image counters but includes host usage
- **THEN** the missing image counters SHALL remain unknown in the log

#### Scenario: Other request types

- **WHEN** an ordinary Responses request includes image tool usage or a native Images request supplies direct usage
- **THEN** the ordinary Responses log SHALL retain its host counters and the native Images log SHALL retain its direct counters

### Requirement: Image request cleanup follows the transport lifetime

After priming an Images request the route MUST close its owned upstream iterator and release the account lease on transport exit, including when a write fails or the body never starts. It SHALL settle the key reservation once from captured image usage, releasing it if none arrived. A client disconnect MUST NOT cause another generation or an account health penalty.

#### Scenario: Departure during headers or a preview

- **WHEN** a streaming generation or edit loses its client during the response start or preview send
- **THEN** the underlying stream is closed and the account slot is free when the request exits
- **AND** tracked settlement releases the reservation once if usage has not arrived

#### Scenario: Departure after confirmed usage

- **WHEN** a write fails after the provider reports image usage in a terminal response
- **THEN** the reported usage is settled once, even if the client did not receive the final image

#### Scenario: Settlement precedes the final stream marker

- **WHEN** a generation or edit using the Responses adapter reaches `[DONE]` after success or error
- **THEN** the route MUST close the upstream, free the account slot and register tracked settlement before sending the marker
- **AND** a disconnect during that write MUST NOT trigger a second settlement

#### Scenario: Collection is cancelled

- **WHEN** a non-streaming Images request using the Responses adapter is cancelled after its first event
- **THEN** the upstream is closed and the same settlement policy applies before cancellation propagates

#### Scenario: Cancellation repeats while closing

- **WHEN** further cancellations arrive during owned cleanup
- **THEN** cleanup completes without duplicate settlement or loss of the original cancellation

### Requirement: Operators can distinguish unconfirmed image results

Each Images attempt MUST persist the effective public model on the first log insert. A disconnect before provider confirmation or an upstream EOF MUST preserve the interruption reason and show a localized prompt to check the result and usage before retrying. Log write failure MUST NOT trigger another generation or interfere with reservation cleanup.

#### Scenario: An image request ends before confirmation

- **WHEN** a client leaves during a native image POST or a Responses request before its terminal event
- **THEN** the request log shows the public model, `cancelled` and `client_disconnected`
- **AND** the row and dialog identify the image outcome as unknown without changing the original error or usage

#### Scenario: A provider stream ends early

- **WHEN** the adapter records `stream_incomplete` due to EOF before the terminal event, including EOF before the first frame
- **THEN** the log remains an error with the same reconciliation guidance
- **AND** ordinary text interruptions, confirmed images and explicit rejections do not get that guidance

#### Scenario: Saving the request log fails

- **WHEN** persisting the attempt fails after the provider has received the image request
- **THEN** the failure is observable in operational logs and there is no automatic new image request
- **AND** the slot is released and reservation settlement still has exactly one owner

### Requirement: Image routes expose bounded operational observability

The system SHALL emit structured completion logs and Prometheus metrics for `/v1/images/generations` and `/v1/images/edits`. Labels MUST be limited to route, effective public model, stream flag, HTTP status and outcome. They MUST NOT contain prompts, image bytes, file names, access tokens or raw upstream payloads. A pure ASGI middleware MUST stamp the duration start time in the request scope state before authentication, body admission or handler execution.

#### Scenario: Successful image request records completion telemetry

- **WHEN** an `/v1/images/generations` or `/v1/images/edits` request completes successfully
- **THEN** the service emits an `images_route_complete` log line with the public image route, public model, stream flag, status, outcome, and duration
- **AND** increments `codex_lb_image_requests_total` and observes `codex_lb_image_request_duration_seconds` with the same bounded labels

#### Scenario: Failed image request records completion telemetry

- **WHEN** an image request is rejected by validation or mapped from an upstream/image-generation error
- **THEN** the service emits the same bounded `images_route_complete` fields with a non-success outcome
- **AND** increments the image request counter and duration histogram without logging prompt or binary image content

#### Scenario: Pre-handler rejection measures duration from ingress

- **WHEN** an image route request is rejected before its handler runs (for example an oversized multipart upload or a missing API key)
- **THEN** the recorded duration uses the start time stamped into the request scope state at HTTP ingress
- **AND** non-image HTTP paths and WebSocket scopes receive no such stamp

### Requirement: Codex-base Images API aliases

`POST /backend-api/codex/images/generations` and `POST /backend-api/codex/images/edits` MUST match their `/v1/images/*` counterparts for authentication, validation, account routing, observability, responses and errors. The aliases MUST stay out of OpenAPI. Non-streaming `gpt-image-2` MUST use native Images POSTs without a Responses host or second dispatch. Streaming and legacy models SHALL use the Responses adapter.

#### Scenario: Codex-base edit input is decoded before delegation

- **WHEN** a client sends a Codex JSON `images` array with base64 `image_url` data URLs
- **THEN** the alias accepts and decodes each entry before delegating to the existing edit pipeline

#### Scenario: Native JSON edit or generation

- **WHEN** a scoped key requests a non-streaming GPT Image 2 generation or edit
- **THEN** the selected account sends the validated JSON to the matching Images endpoint, and the proxy records image usage and settles the reservation once
- **AND** an upstream failure releases the reservation without replay through Responses

#### Scenario: Native image diagnostics and accounting

- **WHEN** a native image request succeeds or returns an upstream HTTP error
- **THEN** the proxy SHALL forward a safe `x-codex-imagegen-request-id` when supplied, without replacing the proxy request ID or forwarding unrelated upstream headers
- **AND** the request log SHALL use the effective image model selected after key enforcement

#### Scenario: Codex-base image generation uses the existing handler

- **WHEN** a Codex client sends `POST /backend-api/codex/images/generations`
  with an invalid image model
- **THEN** the service returns the same 400 OpenAI `invalid_request_error` with
  `param: model` as `POST /v1/images/generations`

#### Scenario: Codex-base image editing uses the existing handler

- **WHEN** a Codex client sends JSON `POST /backend-api/codex/images/edits`
  without a non-empty `images[].image_url` data URL
- **THEN** the service returns a 400 OpenAI `invalid_request_error` with
  `param: images`, rather than `405 Method Not Allowed` or a missing-prompt error

#### Scenario: Codex-base alias failures before the handler record route observability

- **WHEN** a request to `POST /backend-api/codex/images/generations` or
  `POST /backend-api/codex/images/edits` fails before the route handler runs
  (for example API-key authentication or request-body validation handled by
  the shared exception layer)
- **THEN** the service records the `images_route_complete` observability entry
  (log and metrics) with the same `generations`/`edits` route label as the
  `/v1` counterpart, exactly once

### Requirement: Image edit multipart uploads are authorized and bounded

`POST /v1/images/edits` MUST complete its existing proxy authorization dependencies before reading multipart body bytes. It MUST accept at most 16 source-image file parts across `image` and `image[]`, at most one `mask`, no unknown file-part names, no more than 32 text fields of at most 256 KiB each, every individual file smaller than 50,000,000 bytes, fewer than 50,000,000 bytes across all source images and the mask, and a complete multipart body no greater than 64 MiB (67,108,864 bytes).

#### Scenario: Dedicated admission precedes generic limits

- **WHEN** a request targets exactly `POST /v1/images/edits`
- **THEN** its encoding gate MUST run outside generic raw and decompression guards regardless of media type
- **AND** requests handled by that gate and unencoded multipart requests MUST reach authorization and dedicated admission without generic rejection
- **AND** unencoded non-multipart requests remain subject to generic admission, including pre-authorization rejection, as do other operations under their existing rules

#### Scenario: Multipart limits and cleanup apply before processing

- **WHEN** the service parses an authorized multipart edit
- **THEN** it MUST enforce both usable declared `Content-Length` and actual streamed bytes, and reject file, aggregate binary and text overflows before retaining the crossing bytes
- **AND** it MUST close spools before usage reservation, account selection, base64 conversion or internal Responses forwarding
- **AND** these bounds MUST apply without a new runtime setting

#### Scenario: Parser rejections retain the public API contract

- **WHEN** the multipart parser rejects an edit
- **THEN** byte-limit failures MUST return HTTP 413 `payload_too_large` of type `invalid_request_error`, with `param` set to `image` or `mask` when the part is known
- **AND** syntax, count and required-field failures MUST retain OpenAI-compatible invalid-request behavior
- **AND** every rejection MUST emit exactly one bounded image-route observation with HTTP status and `outcome = invalid_request`

#### Scenario: Unauthorized image edit does not consume the body

- **WHEN** an image-edit request fails the existing proxy API-key authorization
- **THEN** the authentication response is returned before the ASGI request body is consumed
- **AND** no multipart temporary file is created
- **AND** exactly one auth-error route observation is recorded without parsing the multipart body, using bounded pre-parse labels

#### Scenario: Bounded image edit remains compatible

- **WHEN** an authorized image-edit request supplies at least one source image, an optional mask, required text fields, and all parts are within their limits
- **THEN** the service preserves the ordered `image` and `image[]` bytes, content types, mask, and validated form fields through the existing image-edit pipeline

#### Scenario: Source image count combines canonical and bracketed keys

- **WHEN** the combined number of `image` and `image[]` file parts exceeds 16, the request contains more than one `mask`, or an unknown file-part name is present
- **THEN** the service returns an OpenAI-compatible HTTP 400 invalid-request response
- **AND** no image bytes are base64-encoded or forwarded internally

#### Scenario: Declared or streamed image-edit body exceeds its limit

- **WHEN** a usable `Content-Length` exceeds 64 MiB or actual streamed multipart bytes cross 64 MiB
- **THEN** the service returns HTTP 413 with OpenAI error `code = payload_too_large` and `type = invalid_request_error`
- **AND** no usage reservation, account selection, base64 conversion, or internal Responses request occurs

#### Scenario: Image binary limit is exceeded

- **WHEN** one source image or mask reaches 50,000,000 bytes, or their combined binary bytes reach 50,000,000
- **THEN** the service returns HTTP 413 with OpenAI error `code = payload_too_large`, `type = invalid_request_error`, and the applicable `image` or `mask` parameter
- **AND** bytes beyond the applicable limit are not retained in a spool or handler buffer

#### Scenario: Image text-field resources are bounded

- **WHEN** an image-edit request exceeds 32 text fields or 256 KiB in any text part
- **THEN** the service rejects the request with the documented OpenAI-compatible count or byte-limit response
- **AND** it records one invalid-request route observation without invoking image-edit route logic

#### Scenario: Compressed image edit is rejected without prebuffering

- **GIVEN** image edit has passed proxy authorization
- **WHEN** it declares a non-identity `Content-Encoding`
- **THEN** the service returns HTTP 400 with OpenAI error `code = invalid_request_error` and `type = invalid_request_error` before reading the request body
- **AND** a no-op `identity` encoding is handled as an ordinary multipart request governed by the 64 MiB dedicated body limit
- **AND** exactly one invalid-request route observation is recorded without parsing the multipart body

#### Scenario: Generic ingress does not preempt encoded image-edit authorization

- **GIVEN** an image-edit request fails proxy authorization
- **WHEN** it declares a non-identity `Content-Encoding` and a `Content-Length` greater than the generic raw HTTP budget
- **THEN** the existing authentication response is returned instead of a generic HTTP 413 or encoded-body HTTP 400
- **AND** the request body is not consumed
- **AND** exactly one auth-error route observation is recorded

#### Scenario: Image-edit cleanup preserves transport failures

- **WHEN** parsing succeeds, fails a limit, encounters malformed multipart, receives a client disconnect, or is cancelled
- **THEN** every created multipart spool is closed
- **AND** disconnect and cancellation are not converted to HTTP 413

### Requirement: Daybreak capability intent fails closed on Images HTTP routes

With `X-Codex-LB-Required-Capability`, Codex-base and `/v1` image generations and edits MUST authenticate the proxy key even if global key checks are disabled. They MUST then reject with HTTP 400 `required_capability_transport_unsupported` before any parsing beyond framework validation, model-source lookup, reservation, account selection, Responses construction or dispatch. The rejection MUST emit one bounded `images_route_complete` observation. Headerless behavior MUST stay unchanged.

#### Scenario: Authenticated Daybreak image request fails closed

- **WHEN** the Daybreak provider sends a generation or edit request with its valid proxy API key and capability carrier
- **THEN** the Images route returns HTTP 400 `required_capability_transport_unsupported`
- **AND** no model source, reservation, account, internal Responses request, or upstream attempt is selected
- **AND** exactly one bounded invalid-request route observation is emitted

#### Scenario: Daybreak image request authenticates before transport denial

- **WHEN** a capability-bearing generation or edit request omits the proxy API key or supplies an invalid key
- **THEN** the Images route returns the existing HTTP 401 `invalid_api_key` response
- **AND** no image body is decoded and no account or upstream request is selected

#### Scenario: Ordinary Images behavior remains unchanged

- **WHEN** an Images request omits the required-capability carrier
- **THEN** the route retains its existing authentication, validation, account-routing, observability, and response behavior

### Requirement: Internal host selection
Only routes using the Responses adapter MUST select the first visible, unsuppressed host in this order: `gpt-5.6-sol`, `gpt-6-astra`, `gpt-5.5`. For account-scoped API keys, selection MUST consider only candidates compatible with the key's selectable assigned accounts. If none qualifies, they MUST use `gpt-5.6-sol`. The public image model and default account-probe host order MUST remain unchanged.

#### Scenario: Cold registry prefers the current host
- **WHEN** the registry uses the bootstrap catalog
- **THEN** the resolver applies the same Images candidate order and fallback as for a populated registry

#### Scenario: Preferred model unavailable in registry
- **WHEN** only `gpt-5.5` has registry plan visibility without suppression
- **THEN** the internal model is `gpt-5.5`

#### Scenario: Account-scoped API key selects a compatible host
- **GIVEN** `gpt-5.6-sol` is visible only for `pro` accounts and `gpt-5.5` is visible for `plus` accounts
- **WHEN** an API key scoped to a `plus` account sends an Images request
- **THEN** the internal model is `gpt-5.5`

#### Scenario: No candidate qualifies
- **WHEN** no Images candidate has plan visibility without suppression
- **THEN** the selected host is `gpt-5.6-sol` and existing downstream error handling applies