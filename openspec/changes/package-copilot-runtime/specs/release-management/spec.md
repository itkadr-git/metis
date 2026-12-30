# Spec Delta

## ADDED Requirements

### Requirement: Copilot runtime is a verified build artifact

The standard and distroless image builds SHALL obtain the Copilot runtime through the SDK-pinned downloader with release checksum verification and SHALL copy the resulting complete bundle into the final image. Runtime startup MUST NOT download a CLI or depend on builder caches.

#### Scenario: Candidate image is self-contained for local runtime startup

- **GIVEN** a successfully built standard or distroless candidate
- **WHEN** its default SDK runtime is started with networking disabled
- **THEN** the preinstalled compatible runtime answers local ping and stops without downloading assets
