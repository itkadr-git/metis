# Images API compatibility context

## Purpose and scope

codex-lb exposes OpenAI-compatible `/v1/images/*` endpoints and Codex-native
aliases below `/backend-api/codex/images/*`. The native aliases let Codex's
built-in `$imagegen` tool use the same account selection, validation, usage
accounting and validation as other image clients. For non-streaming GPT Image 2 the proxy calls Codex Images directly. Streaming and legacy requests still use Responses.

Codex client setup is part of this compatibility boundary. A working server
route is insufficient when a custom-provider gateway hides the image tool
before it makes an HTTP request.

## Model discovery and direct API example

`GET /v1/models` and `GET /backend-api/codex/models` expose catalog models;
they do not enumerate every model accepted by the Images compatibility
adapter. An absent `gpt-image-2` entry therefore does not, by itself, mean
that image generation is unavailable. The public Images model defaults to
`gpt-image-2`; the internal Responses host model is selected separately.

For a deployment exposing the Images routes, this direct request generates
one image and saves the JSON response (including `data[0].b64_json`):

```bash
curl --fail-with-body http://127.0.0.1:2455/v1/images/generations \
  -H "Authorization: Bearer ${CODEX_LB_API_KEY}" \
  -H 'Content-Type: application/json' \
  -d '{"model":"gpt-image-2","prompt":"A blue ceramic mug on a wooden table","n":1,"size":"1024x1024","quality":"medium"}' \
  -o image-response.json
```

Use a key issued by your deployment when API-key authentication is enabled;
omit the Authorization header when authentication is disabled. Successful
requests consume upstream quota. A catalog entry is not proof of account
entitlement, and a key's model allowlist still applies to Images requests.

When diagnosing failures, distinguish an unavailable route in an older
deployment from authentication/model-policy errors and upstream host or account
errors. If the direct API works but Codex does not expose `$imagegen`, check
the provider eligibility and session initialization notes below instead of
adding a catalog model or hardcoding the internal host.

## Codex provider eligibility

Codex has two distinct provider-authentication paths that can make built-in
image generation eligible:

1. A provider with `requires_openai_auth = true` and current authentication
   backed by Codex. This is the path used by the standard codex-lb examples in
   the README; it does not require an actor-authorization header.
2. A provider that deliberately skips OpenAI login with
   `requires_openai_auth = false` and supplies a non-empty
   `x-openai-actor-authorization` entry in `http_headers`.

For the second path, a minimal provider fragment is:

```toml
base_url = "http://127.0.0.1:2455/backend-api/codex"
wire_api = "responses"
requires_openai_auth = false
http_headers = { "x-openai-actor-authorization" = "codex-lb" }
```

The static `codex-lb` value is a non-secret client capability marker. It does
not authenticate requests to codex-lb. A deployment that requires codex-lb API
key authentication must still configure `env_key = "CODEX_LB_API_KEY"` and
provide that credential independently.

## Verified upstream behavior

This contract was checked against `openai/codex` commit
[`0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce`](https://github.com/openai/codex/commit/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce)
(2026-07-10):

- Codex recognizes the actor-authorized path only when
  `requires_openai_auth` is false and `http_headers` contains a
  case-insensitive, non-empty `x-openai-actor-authorization` entry
  ([source](https://github.com/openai/codex/blob/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce/codex-rs/model-provider-info/src/lib.rs#L400-L408)).
- Image-tool planning accepts either that actor-authorized path or
  `requires_openai_auth = true` with current Codex-backend authentication. It
  also checks provider image-generation capability and model image input
  modality before exposing the tool
  ([source](https://github.com/openai/codex/blob/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce/codex-rs/core/src/tools/spec_plan.rs#L372-L399)).
- The standalone image extension applies the corresponding provider eligibility
  checks before registering its tool
  ([source](https://github.com/openai/codex/blob/0d1733b5e9ea027a0ff9d75cc3e11103f045f1ce/codex-rs/ext/image-generation/src/extension.rs#L36-L45)).
- The published Codex configuration schema supports provider `http_headers` as
  a string-to-string map in `config.toml`
  ([configuration reference](https://developers.openai.com/codex/config-reference/)).

These conditions are alternatives. Adding the actor marker to a provider that
keeps `requires_openai_auth = true` does not activate the actor-authorized path.

## Constraints and security boundary

- The marker MUST NOT be described as authentication accepted by codex-lb.
- The marker does not replace `Authorization: Bearer ...` when API-key auth is
  enabled.
- The header value must be non-empty. No secret storage or rotation mechanism is
  appropriate for the static `codex-lb` value.
- The provider `base_url` remains the Codex base, not `/v1`, because the built-in
  image client joins `images/generations` and `images/edits` directly onto it.

## Failure modes and operations

- A `requires_openai_auth = false` provider without the marker does not satisfy
  the actor-authorized eligibility path.
- Provider capability state is initialized for a thread. Start a new Codex
  session after changing provider eligibility settings.
- A missing or invalid codex-lb API key still produces the normal proxy
  authentication error even when the actor marker is present.
- Route-level validation and upstream errors remain governed by the normative
  requirements in [spec.md](./spec.md).

## Example user flow

1. Choose the Codex-backed authentication path documented in the README, or
   configure both `requires_openai_auth = false` and the actor marker.
2. Preserve `env_key = "CODEX_LB_API_KEY"` when the deployment requires it.
3. Start a new CLI or IDE session and invoke `$imagegen`.
4. When the remaining model and feature gates allow the tool, Codex posts to
   `/backend-api/codex/images/generations` or
   `/backend-api/codex/images/edits`; codex-lb handles the request through the
   existing Images compatibility pipeline.

## JSON image results

The OpenAI SDK reads `output_format` from the response envelope. Use the actual raster format even when the provider supplied a different label. Keep the existing 64 MiB limit on native JSON bodies, and the 16 MiB per-event limit for the Responses transport. Both paths use the same bounded worker and pixel limit as the streaming decoder. The Responses collector drops pending images when their count exceeds 16 or their encoded data exceeds 64 MiB. It still captures terminal usage. The native validator retains extra response fields and corrects an item-level format label if present. A broken result may already have incurred usage: transfer it once, return a bounded error, and tell clients that honor `x-should-retry` to stop.

## Private image delivery

Clients save `b64_json` from the generation or edit response. HTTP caches must not store results. This policy is independent of model prompt caching and account affinity. A diagnostic request or image ID is not a download link. The Codex JSON edit route requires inline data URLs. API-key revocation and expiry gate new requests, including requests using a warmed authorization cache.

If operators enable the conversation archive, it can record full Responses traffic, including images. Reading those records requires the dashboard's `conversations:read` permission and does not invoke a model. The archive has a separate retention policy. Its response is also marked `private, no-store`.

## Streaming image delivery

A Responses `output_item.done` image is provisional. Both JSON and SSE wait for `response.completed` with a response object. The provider can supply the entire result at this point or just update a matching item's metadata. A stable ID identifies a result. If one ID is absent, use the same explicit output position, counting reasoning and text items too. An absent index is not zero. Equal bytes alone never identify a result. If a new terminal image could be a copy of an unmatched unindexed item and either lacks an ID, the adapter rejects the ambiguous set.

A missing `result` field keeps the matching file. An explicit null, different file, conflicting identity or prior failed or incomplete item rejects the set. A known ID cannot change explicit positions. A bare end marker preserves any earlier item error. The adapter captures reported image usage even on rejection. JSON orders indexed results by position, then unindexed results by arrival. SSE delivers results in first-seen order and reports usage only on the last completed image. An interruption discards provisional results and ends with an `error` and `[DONE]`.

The decoder checks PNG, JPEG and WebP files in a bounded worker, retaining original bytes and reporting the detected format. Discard an unreadable preview while waiting for the result. A broken final image fails the request, retaining any usage reported by the provider. The frame limit is 16,777,216 pixels. The adapter retains up to 16 provisional images and 64 MiB of encoded results per stream. `tests/integration/test_image_stream_files.py` exercises network fragmentation and the preview-before-completion boundary.

## Client cancellation

An Images stream may already hold a provider connection and a quota reservation before the first response header is sent. The transport owner closes the body, translator, replay iterator and upstream, including when the client leaves during a write. The JSON collector uses the same protected settlement when interrupted. Usage can arrive in the first upstream event; capture it before any downstream send. Only `tool_usage.image_gen` governs the image charge. A disconnect releases unconsumed reservations and leaves the account available. Waiting for ASGI exit alone races a client that drains tracked work immediately after `[DONE]`. The Responses adapter releases the slot and registers settlement before writing this marker. The database commit can finish asynchronously. See `tests/integration/test_image_stream_disconnect.py` and `tests/integration/test_image_collect_cancel.py`.

## Image usage in the request log

The Images adapter sets the public model on the internal request as private metadata. For each translated attempt the stream captures input, output and cached input from terminal `response.tool_usage.image_gen` before yielding the frame. The first log insert uses that public model and its counters. Explicit zeroes are reported; absent counters stay unknown. The host's `response.usage` still drives routing measurements, including throughput, and ordinary Responses logs. Native Images use their direct usage. A response ID alone is not unique across attempts or keys, so there is no later correction by ID.

## Unconfirmed outcomes

The request log API sets `imageOutcomeUnknown: true` for a supported built-in image model with a downstream cancellation before confirmation or upstream EOF before a terminal event. Native POST cancellation is identified while waiting for the response, not while validating a received response. The UI displays the original category and error with a reminder to check the file and usage. Log persistence is separate from billing: an insert failure leaves an operational warning, not a retried generation.

## Masked edits

The [OpenAI edit parameters](https://github.com/openai/openai-python/blob/main/src/openai/types/image_edit_params.py) define fully transparent pixels as the area to edit on the first input image. Additional images stay in order as references. The mask is a separate PNG, never a reference image or a prompt suffix. The [Responses image generation tool](https://developers.openai.com/api/docs/guides/image-generation#edit-an-image-using-a-mask) receives `input_image_mask.image_url`; [native JSON edits](https://developers.openai.com/api/reference/resources/images/methods/edit) receive `mask.image_url`.

[Masked edit admission](spec.md#requirement-masked-edits-validate-both-rasters-before-dispatch) decodes the first source, releases its pixel buffer, and checks a single still PNG against those dimensions off the event loop. Each image has a 16,777,216-pixel ceiling under the shared two-worker image budget. A PNG missing the last four bytes can have readable dimensions and pixels; the complete end chunk check catches this before a quota reservation. The mask must include fully transparent pixels. The adapter passes the original alpha and bytes through intact. Traces omit bodies containing masked edits. HTTP and Responses stream errors containing inline image data are sanitized before the public response and request log are produced. Upstream rejection ends the edit. The loopback integration tests use a deterministic compositor; actual model adherence to a mask requires visual acceptance.

## Internal host compatibility

Non-streaming Codex `gpt-image-2` requests do not select a text host.
Only the Responses adapter selects a host. It prefers `gpt-5.6-sol`, then
`gpt-6-astra` and `gpt-5.5`, using registry plan visibility and suppression.
For account-scoped API keys, host selection considers only candidates
compatible with the key's selectable assigned accounts. With no candidate
visible, they default to Sol. Default account probes retain their separate
Luna-then-5.5 selection. Visibility does not establish account entitlement.
Existing errors are preserved; no host retry is performed. Public image models
and explicit account-probe models are unchanged.
