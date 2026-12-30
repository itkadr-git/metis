# Design

## Context

`RuntimeConnection.for_default()` selects in-process FFI unless overridden. With no `COPILOT_CLI_PATH`, SDK 2.0.16 calls `ensure_runtime_wrapper()` during client construction and downloads the pinned CLI release. The default therefore fails before `client.start()` in the current image.

## Decisions

- Add a `copilot-runtime-build` stage after each Python dependency stage. Invoke the SDK's own downloader with `--in-process`; it fetches `SHA256SUMS.txt`, verifies the release archive and provisions the wrapper, native library and assets.
- Resolve the SDK cache path on the build platform and copy that complete directory to `/opt/copilot`. The path remains architecture-independent in the final image.
- Set `COPILOT_CLI_PATH=/opt/copilot/copilot` and `COPILOT_SKIP_CLI_DOWNLOAD=1` in both runtimes. A missing or incompatible bundle fails explicitly instead of triggering an unplanned download.
- Parameterize packaging tests over `Dockerfile` and `Dockerfile.distroless`. Acceptance starts the real default client with `network=none`, performs local ping and stops it. This checks the runtime boundary, not provider authentication or model execution.

## Risks / Trade-offs

The final image grows by the verified runtime bundle, while builder caches and download directories remain outside it. The build needs public GitHub access, but deployed containers no longer depend on runtime release downloads or writable SDK caches.
