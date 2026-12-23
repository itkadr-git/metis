## Why

The Images adapter treats a mask as another reference image and appends an instruction to edit opaque pixels. The Codex JSON handler drops `mask` entirely. Both can turn a regional edit into a different operation while still consuming quota.

## What Changes

- Use the dedicated mask field on each transport. Keep the original prompt, first image, references and mask alpha intact.
- Validate inline PNG masks against the first source before dispatch and reservation. Reject malformed or unsupported masks instead of silently editing without them.
- Exercise JSON and streaming requests against a local HTTP provider, checking request bytes, output pixels and accounting.

## Capabilities

### Modified Capabilities
- `images-api-compat`: mask handling and edit request translation.

## Impact

Images Edits multipart and Codex JSON handlers, the Responses image tool adapter, API documentation and tests. No data migration or runtime configuration.
