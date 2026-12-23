## ADDED Requirements

### Requirement: Grok model discovery is bounded and scoped to the authorized account

The gateway SHALL use the service route or explicitly allowed direct egress to read a bounded catalog from the fixed endpoint, reject redirects, errors, invalid or empty lists, and deduplicate supported IDs. It SHALL track attempts and last successful inventory separately per provider and account. Stale results MUST NOT replace newer observations. Managed inference SHALL require a current grant with confirmed model support.

#### Scenario: Different account catalogs

- **WHEN** two active accounts return disjoint sets of supported models
- **THEN** each managed model may use only the account with matching support, and deleting an account removes its derived rows

#### Scenario: A late observation loses

- **WHEN** an earlier refresh finishes after a newer refresh or a credential replacement
- **THEN** the stale result cannot change the active inventory or provision its models

#### Scenario: Partial provider failure

- **WHEN** a later refresh fails or returns invalid data
- **THEN** the last successful model snapshot remains and the failed attempt is distinguishable from a successful empty inventory

### Requirement: Grok source provisioning is idempotent and preserves operator policy

Successful discovery SHALL provision at most one managed Grok source using the pinned endpoint and public `grok/<slug>` IDs mapped to observed upstream IDs. It MUST NOT assign keys, overwrite operator metadata, enable a disabled source or guess among conflicting manual sources. A managed source SHALL require explicit client-key assignment. A retry MUST NOT create duplicates.

#### Scenario: Two simultaneous authorizations

- **WHEN** two accounts complete setup together
- **THEN** there is one managed source with unique mappings and no added key assignments

#### Scenario: Existing configuration

- **WHEN** discovery encounters a manually configured or disabled source
- **THEN** the operator sees its setup state and the configuration is preserved

#### Scenario: A key without an explicit assignment

- **WHEN** an unassigned key requests an automatically provisioned Grok model
- **THEN** selection refuses the request without dispatch to any provider
