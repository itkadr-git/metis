## MODIFIED Requirements

### Requirement: Footer version update indicator

The dashboard footer SHALL show the running Metis version, falling back to the packaged dashboard version when the runtime API is unavailable. It SHALL display an update icon only for a newer stable release confirmed by the Metis runtime API with the expected Metis release URL.

#### Scenario: Newer release is available

- **WHEN** `GET /api/runtime/version` returns `updateAvailable: true` with a stable `latestVersion` and the Metis release URL
- **THEN** the footer renders an accessible update icon beside the current version
- **AND** the icon links to `https://github.com/itkadr-git/metis/releases/latest`
- **AND** the icon title or accessible label includes the latest version

#### Scenario: Version lookup is unavailable

- **WHEN** `GET /api/runtime/version` fails or returns no newer version
- **THEN** the footer continues showing the current version without an update indicator

#### Scenario: Old backend points to another project

- **WHEN** the runtime response reports an update from another repository
- **THEN** the footer keeps the running version and omits the update link
