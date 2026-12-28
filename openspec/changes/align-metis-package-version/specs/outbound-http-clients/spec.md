## MODIFIED Requirements

### Requirement: Runtime version status checks latest GitHub release

The dashboard-auth protected runtime API SHALL report the running Metis package version, latest stable version when available, update availability and lookup time. It SHALL cache lookups in-process, use only the `itkadr-git/metis` GitHub latest-release endpoint without following redirects, and return the Metis release page. Failures SHALL preserve the running version without exposing credentials or upstream text.

#### Scenario: Latest release is newer than current version

- **WHEN** the running version is `1.19.0`
- **AND** the GitHub latest release tag is `v1.20.0`
- **THEN** the runtime version status reports `currentVersion: "1.19.0"`, `latestVersion: "1.20.0"`, and `updateAvailable: true`

#### Scenario: GitHub lookup fails

- **WHEN** the GitHub latest release lookup fails
- **THEN** the runtime version status API still returns the current version
- **AND** `updateAvailable` is `false`

#### Scenario: No trustworthy stable release is available

- **WHEN** GitHub returns a redirect, draft, prerelease or invalid version
- **THEN** the API returns no latest version and no update indication, and a repeated request within the failure cache lifetime causes no new lookup
