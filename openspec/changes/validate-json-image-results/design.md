# Design

## Context

The Responses adapter collects a terminal response, while native GPT Image 2 receives JSON directly. The OpenAI client reads `output_format` on the envelope. Native JSON may include extra item fields. Invalid output can still incur usage.

## Goals / Non-Goals

Verify still PNG, WebP and JPEG content and report a truthful envelope. Do not transcode, synthesize alpha, add image storage, or broaden accepted request counts or formats.

## Decisions

Reuse the bounded Pillow decoder and preserve the existing 16 MiB SSE event and 64 MiB native body budgets. Inspect images off the event loop. Keep provider metadata when correcting native format labels. Reject a mixed-format response rather than publishing an ambiguous label. Hand off native usage under cancellation protection when validation yields. Return a bounded error with `x-should-retry: false` on unreadable results: the OpenAI SDK otherwise automatically repeats 502s.

## Risks / Trade-offs

Clients that ignore the retry header remain responsible for their own retry policy. Decode work incurs CPU cost; the existing shared worker limiter bounds concurrency. The format is detected from the contents, independent of the requested extension.
