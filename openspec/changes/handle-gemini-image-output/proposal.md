# Proposal

## Why

The internal Gemini Responses adapter only accepts text and function results. A model that can return a finished image needs a separate opt-in and a checked delivery path for generation and single-image edits.

## What Changes

- Permit explicit project mapping choices for generating an image and editing a supplied image. Verify each operation separately through a fixed, authorized probe.
- Translate a single image request and validate its final inline result for buffered and streaming delivery, sharing the existing dispatch, image decoder and accounting paths.
- Keep private thought images and provider fields out of deliveries. Treat unsupported previews and masks as local errors.

## Capabilities

### New Capabilities

### Modified Capabilities

- `model-source-routing`: scoped Gemini image output, request and result validation, availability evidence and settlement.

## Impact

Internal Gemini adapter and its tests only. Existing public connector scope, HTTP routes, schema and dependencies stay in place.
