# Proposal

## Why

The normalized native and v1 requests retain inline user images, but the Gemini adapter currently rejects every non-text message part. A later question cannot refer to an image and a replacement cannot be distinguished from the original in signed history. Codex already has bounded local GIF conversion, and the image response path already verifies still rasters.

## What Changes

- Prepare user-supplied inline images only when the selected source and model have vision enabled.
- Preserve the original order of text and images in native `inlineData`. Verify still images and convert GIF frame zero with the existing bounded decoder.
- Bind the signed history to the resulting media, enforce per-request resource bounds and redact native image traces.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: require capability-gated validation, projection and replay isolation for Gemini image input.

## Impact

Internal adapter, shared image validation and privacy helpers, tests and capability context. This slice covers input only. It adds no route, provider credentials or image generation tool.
