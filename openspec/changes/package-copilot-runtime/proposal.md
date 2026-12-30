# Proposal

## Why

The real RC image cannot construct the default Copilot SDK client: its in-process runtime is absent, so the SDK attempts to download Copilot CLI 1.0.129 before `start()`. An offline or restricted deployment therefore fails before any session or quota call.

## What Changes

- Provision the SDK-pinned runtime during the Docker build through `python -m copilot download-runtime --in-process`, including checksum verification by the SDK.
- Copy the complete runtime bundle into both standard and distroless images and set the stable `COPILOT_CLI_PATH`.
- Disable runtime downloads and add packaging regressions plus a real no-network start/ping/stop acceptance check.

## Capabilities

### Modified Capabilities

- `copilot-session-v1`: the packaged default runtime starts without runtime downloads.
- `release-management`: both image variants carry the compatible Copilot runtime.

## Impact

Docker build stages, runtime environment, packaging unit tests and documentation. Build-time network access downloads only the public verified runtime; no account, credential, model request or live-provider acceptance is implied.
