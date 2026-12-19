## ADDED Requirements

### Requirement: Metis product identity

The dashboard SHALL present the product as Metis in the desktop and mobile brand labels and browser title. Its source-repository link SHALL target `https://github.com/itkadr-git/metis`. Existing browser storage keys, CLI commands, API paths, and other compatibility identifiers SHALL remain unchanged.

#### Scenario: Desktop and mobile brand

- **WHEN** the dashboard renders desktop or mobile navigation
- **THEN** the visible product name is Metis

#### Scenario: Repository link

- **WHEN** an operator opens the source-repository link
- **THEN** the target is the Metis repository
