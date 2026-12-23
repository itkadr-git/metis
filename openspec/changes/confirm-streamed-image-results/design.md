## Decisions

Reuse the existing transport SSE parser. The API adapter receives complete event blocks. Store image items until `response.completed`; the gateway can forward the preview while the result is still pending. Merge repeated item IDs with terminal output in first-seen order and support results that appear only at completion. Limit the provisional set to 16 items and 64 MiB of encoded results. Check terminal failures before emitting any final result. Preserve the existing one-time usage capture and public event types.

Validate returned PNG, JPEG and WebP frames in a bounded image worker before publishing them. Apply the existing SSE event byte limit to base64 input and a 16,777,216-pixel ceiling before loading a still image. Discard invalid intermediate previews and allow the same upstream request to finish. A corrupt final frame produces one error, with upstream usage retained. Replace opaque success tokens in the affected tests with small decodable raster fixtures.

## Verification

Use a local streaming HTTP provider which writes split CRLF delimiters and splits the base64 body across reads. Make the provider wait for the test client to decode a preview before releasing the next event. Check image pixels, order, authenticated scope, the usage reservation and a single dispatch on all four public/Codex generation and edit routes. Exercise EOF before and after the item, terminal-only output, a late error and an incomplete status, with a stub only at the layer under test.
