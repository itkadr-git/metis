## ADDED Requirements

### Requirement: Operators can preview Grok source reconciliation without writing

`POST /api/provider-accounts/grok/auth/sync/preview` SHALL require dashboard admin and write access. For a saved account it SHALL return a safe plan based on the current grant and source configuration. A preview MUST NOT change accounts, attempts, inventories, mappings, assignments or access policy. Only a ready plan SHALL carry a comparison revision. A stale account, source selection or catalog generation MUST NOT produce an actionable plan.

#### Scenario: An existing account has no source

- **WHEN** an active stored Grok account with no source successfully reads its catalog
- **THEN** the preview proposes creation of the managed source with the observed public names, and repeated previews leave the database untouched

#### Scenario: A configured source has operator mappings

- **WHEN** an observed ID already has a custom name, price or disabled mapping
- **THEN** the preview retains it and proposes only missing models without a public name collision
- **AND** it distinguishes disabled mappings, names not confirmed for this account and public name conflicts

#### Scenario: Source choice is required

- **WHEN** multiple sources exist and no choice was made
- **THEN** the preview returns the candidates without choosing one or calling the provider
- **AND** choosing a compatible source previews only that source and preserves the other candidates

#### Scenario: An unsafe proposal is withheld

- **WHEN** the account or chosen source is inactive, the endpoint configuration is invalid, discovery fails, or current facts change during discovery
- **THEN** the response reports the corresponding safe status without a revision or a writable plan
- **AND** it includes no credentials, raw metadata or provider error body
