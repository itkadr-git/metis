## ADDED Requirements

### Requirement: Operators can identify Grok models without account support

The dashboard snapshot SHALL compare enabled streaming mappings on the unambiguous enabled managed Grok catalog source against the union of successful observations on active, unexpired, current Grok grants. It SHALL use the mapped upstream ID, independently of client-key policy, occupancy and transient request limits. All overview periods SHALL share the same measurement. Collection and display MUST NOT initiate provider calls, sign-in or configuration changes.

#### Scenario: The last supporting account stops confirming a model

- **WHEN** the last confirming account is paused, removed, expired, loses its grant or successfully synchronizes a catalog excluding the model
- **THEN** the next overview for a permitted operator includes its public alias once in the sorted `summary.pool.grokUnsupportedModels` list
- **AND** the localized panel shows the number and names of affected models separately from account counts and links to `/accounts?provider=grok`

#### Scenario: Another account confirms support or existing evidence remains valid

- **WHEN** at least one current account confirms the mapping, even after a transient synchronization failure
- **THEN** that alias is absent from the warning, and a measured empty list produces no warning

#### Scenario: No applicable managed source

- **WHEN** the catalog owner is missing, unselected among conflicting sources, incompatible or disabled
- **THEN** the overview omits the measurement and the UI accepts its absence, including old snapshots
- **AND** disabled or non-streaming mappings never contribute alerts

#### Scenario: The same snapshot serves different readers

- **WHEN** an overview is read by anyone other than a preset or implicit administrator with full account read, account write and conversation read grants
- **THEN** the field is omitted and cached names and actions are hidden in the UI
- **AND** a permitted reader still receives only public names without upstream identifiers, private metadata, source IDs or account credentials
