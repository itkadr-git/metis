## ADDED Requirements

### Requirement: Metis candidate packaging checks the declared version

The local Metis RC image build SHALL require an explicit `vX.Y.Z-rc.N` target and validate all six release-managed fields against it before invoking Docker. The build SHALL use the checked revision for the source archive and include its short commit ID in the local image name. A successful check alone SHALL NOT publish a tag or start a service.

#### Scenario: Consistent but stale metadata

- **WHEN** the requested RC differs from the version in all release-managed files, or a required target is absent or not an RC
- **THEN** the build stops before invoking Docker

#### Scenario: Version and revision agree

- **WHEN** the clean source revision matches the requested candidate version, allowing PEP 440 spelling in the lockfile
- **THEN** the local build uses the version and revision in its image name and checks the package version without writing release metadata
