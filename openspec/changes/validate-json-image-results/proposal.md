# Proposal

## Why

The Images JSON routes accept a non-empty result string even if it is not a readable image. A wrong or absent format label can lead the client to save a valid file with the wrong extension. Streaming already checks image contents.

## What Changes

- Decode JSON results under the existing image worker limit before reporting success.
- Return the format detected in the file, preserving bytes and supported provider metadata.
- Reject unreadable or incomplete results, preserving reported usage and avoiding a second generation.
- Keep the existing Images constraints explicit in shorter requirement summaries and the corresponding acceptance scenarios.

## Capabilities

### Modified Capabilities

- `images-api-compat`: non-streaming generation and editing via the native Codex and Responses paths.

## Impact

Image result validation, HTTP error and success responses, SDK and route tests, and client guidance. No storage or configuration changes.
