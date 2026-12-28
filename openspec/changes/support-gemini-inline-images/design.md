# Design

## Context

The shared normalizers retain user `input_image` parts, including chat-style `image_url` parts converted by v1. The source branch skips Codex GIF normalization. Gemini's text-only mapper rejects these parts before it builds a native request. The catalog already exposes a vision flag on each enabled model.

## Goals / Non-Goals

**Goals:** Validate explicit inline images off the event loop, preserve their positions through conversation replay, and keep the catalog gate, signed history and trace redaction consistent.

**Non-Goals:** Fetching remote media, resolving uploaded files, generation, editing, choosing a paid channel, registering a connector or changing source routing. Provider access and model confirmation remain the responsibility of the caller.

## Decisions

- Use an asynchronous source-aware entry point for normalized Gemini requests. Require the selected enabled Responses source, public model, mapped upstream and Gemini grant to agree. Check vision before decoding and again after the worker returns; keep text-only preparation available without image processing.
- Pass decoded evidence indexed by the exact input URL only within this request. Reuse the image worker limiter, GIF frame-zero conversion and still-raster verifier. Bound the image count, encoded and decoded bytes, pixels, aggregate work and serialized request. Preserve the bytes of still PNG, JPEG and WebP files. Reject unsupported detail controls and media shapes.
- Convert only user image parts to native `inlineData`. Include them in the existing signed prefix. A new picture can be appended after an issued step, but cannot take the place of its original input. Suppress native inline media in traces and error messages.

## Risks / Trade-offs

The first frame represents a GIF. Image verification consumes CPU and memory, so identical files share a decode within a request while each occurrence counts against byte budgets. Local pixel comparison proves transport fidelity; recognition by a live model needs separate acceptance.
