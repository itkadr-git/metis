# Proposal

## Why

On eight isolated generation and edit requests, clients and key limits counted 280 image tokens. The journal counted 205 because six Responses-backed rows used the host model's counters or had no usage.

## What Changes

- Use terminal image-tool input, output and cached input for the initial Images request-log record. Preserve unknown counters when the provider omits them.
- Keep native Images, ordinary Responses, quota settlement and routing measurements on their existing paths.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `images-api-compat`: align public image-model usage in the request log with image generation and editing results.

## Impact

New request-log rows and reports derived from them. No migration, retrospective updates or new settings.
