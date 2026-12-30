# Spec Delta

## ADDED Requirements

### Requirement: Packaged Copilot runtime starts without downloading itself

The Copilot runtime image SHALL include the SDK-compatible wrapper, native in-process library and runtime assets before startup. `COPILOT_CLI_PATH` SHALL select that bundle and automatic runtime downloads SHALL be disabled. Constructing and starting the default client with `mode=empty` SHALL NOT require network access, ambient credentials or a writable SDK download cache.

#### Scenario: Real runtime starts offline

- **GIVEN** the candidate image with no network, provider token or ambient login
- **WHEN** the default Copilot client is constructed, started, pinged locally and stopped
- **THEN** construction does not attempt a download, local ping succeeds and shutdown completes without a model request

### Requirement: Both runtime image variants carry the same Copilot boundary

Standard and distroless Docker builds SHALL provision the runtime with the SDK-pinned `download-runtime --in-process` mechanism and verified release checksums. The final image SHALL contain the complete bundle rather than builder caches or account state. A missing compatible bundle SHALL fail explicitly instead of silently downloading another version.

#### Scenario: Docker packaging remains pinned

- **WHEN** either Dockerfile is inspected or built
- **THEN** the SDK downloader runs only in a build stage, the complete bundle is copied into the runtime and `COPILOT_SKIP_CLI_DOWNLOAD=1` prevents a later fallback download
