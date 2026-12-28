## ADDED Requirements

### Requirement: Verified Cursor access and model inventory are indivisible

Both browser confirmation and personal-key import SHALL require a usable model inventory after owner, exchange and usage checks. Each success SHALL atomically replace just that owner's encrypted grant and observed IDs, including any automatic source changes. The response and protected account list SHALL expose the setup status, mapped public models and observation time. A generic import SHALL NOT assert model support.

#### Scenario: An owner reconnects with different models

- **WHEN** an existing owner successfully reconnects with a changed inventory
- **THEN** only the new IDs are associated with that grant, other owners retain their inventories and a paused account stays paused
- **AND** an opaque account reference remains stable across reconnects for request attribution

#### Scenario: Discovery or persistence fails

- **WHEN** discovery fails, approval expires before writing, or any part of persistence fails
- **THEN** no success audit is emitted and the previous account, observation and configuration remain intact
- **AND** an upstream catalog failure returns the fixed `cursor_catalog_unavailable` error

#### Scenario: An account cannot supply models

- **WHEN** an account is inactive, its grant is expired or unobserved, or its mappings are unusable
- **THEN** the account view indicates the reason and lists no routable models for that account
