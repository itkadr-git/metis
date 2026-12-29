# Proposal

## Why

The Gemini adapter prepares a request and projects a response, but only tests perform HTTP. A stored Google identity does not establish which project can use a model or how a call would be paid for.

## What Changes

- Add an internal exchange for a specifically authorized Gemini API project, scoped model and current Gemini grant. Check the exact native model before forwarding.
- Share the request, outcome, error handling and accounting across buffered and streamed generation. Reject redirects, malformed frames, interrupted streams and stale access.
- Preserve release isolation and leave subscription entitlement and API payment decisions separate.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: require a project-bound internal Gemini API exchange with explicit authority, bounded I/O and safe outcomes.

## Impact

Internal adapter, streaming decoder, existing projection, tests and capability context. No public registration, new credentials, storage migration or automatic billing choice.
