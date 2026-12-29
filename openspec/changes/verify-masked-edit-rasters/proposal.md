# Proposal

## Why

Both edit routes accepted a source or a mask missing the last four PNG bytes. Eight multipart and native JSON test requests, including streaming requests, reached the provider and consumed the test allowance.

## What Changes

- Fully decode the first source and validate the PNG mask before submitting a regional edit.
- Return a field-specific HTTP 400 locally for damaged inputs. Preserve the original bytes, alpha and order of valid inputs.

## Capabilities

### Modified Capabilities

- `images-api-compat`: complete raster checks for the pair of images defining a masked edit.

## Impact

Shared validation on `/v1/images/edits` and `/backend-api/codex/images/edits`. Reuse the bounded raster decoder and image workers. No additional storage or dependencies.
