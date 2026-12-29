## ADDED Requirements

### Requirement: Gemini enrollment pilot configuration is private and revocable

An explicit Gemini API pilot SHALL require private, bounded, unambiguous local configuration for one deployment client, dashboard administrator, verified Google subject, project, billing mode, model list and permitted network route. The offline check MUST report only safe status and counts. The ordinary server MUST ignore pilot files. A missing, expired or changed approval MUST stop further use at the next authorization check.

#### Scenario: An operator validates configuration offline

- **WHEN** an operator checks a complete, current configuration
- **THEN** the check identifies the declared billing mode and model count without contacting a provider, opening a database connection, starting a server or exposing private values
- **AND** unsafe permissions, links, duplicate keys, invalid fields or ambiguous choices result in a fixed error and nonzero exit

#### Scenario: An administrator uses the configured pilot

- **WHEN** a signed-in administrator requests project choices
- **THEN** only the designated administrator receives the offer and the configured choices
- **AND** only the specified Google subject, project and model can authorize an initial catalog check

#### Scenario: Approval changes during enrollment

- **WHEN** the configuration is removed, replaced, expires or becomes unsafe before exchange or during catalog discovery
- **THEN** the next policy check refuses the old attempt and no account or model inventory is committed
- **AND** a replacement requires an explicit new pilot assembly
