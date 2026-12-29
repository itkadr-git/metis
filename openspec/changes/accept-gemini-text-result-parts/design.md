# Design

## Context

The default Responses encoder returns tool text as `input_text` parts; its plain-text mode joins the same fragments without a separator. Both modes omit optional call metadata. The current Gemini replay path validates the issued call and expects one string.

## Goals / Non-Goals

**Goals:** Make equivalent result text portable between encodings for native and v1 normalization, JSON and SSE. Retain the current limits and scope checks.

**Non-Goals:** Media results, client changes, global conversion, additional provider permissions or public endpoints.

## Decisions

- Validate typed output inside the existing result loop, after matching the call ID. Require exact `type` and `text` fields. The generic tool-role converter can discard unsupported parts and is unsuitable for this path.
- Join in order with no separator. An explicit empty list represents an empty result; an absent field is an error. Reuse the Gemini part bound and existing serialized history budget. Compare subsequent signed prefixes using the effective native text.

## Risks / Trade-offs

Mixed output fails in full. An operator can retry a representable continuation with the same live binding. Verification uses isolated provider fixtures and the local client codecs; external acceptance is separate.
