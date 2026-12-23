## ADDED Requirements

### Requirement: Operators can apply a reviewed Grok catalog atomically

`POST /api/provider-accounts/grok/auth/sync/apply` SHALL require dashboard admin and write access and a matching account, source and preview revision. It SHALL recheck discovery and current configuration, commit the observation, source selection and missing mappings together, and preserve existing settings and key assignments. A stale or conflicting plan MUST yield `409 grok_preview_changed` without publishing changes.

#### Scenario: Confirm a new or existing source

- **WHEN** an operator confirms a current plan
- **THEN** the gateway creates the proposed source or selects the existing row by ID, preserves custom and disabled mappings and returns current setup
- **AND** replay or concurrent application of that revision creates no duplicate rows

#### Scenario: The plan changed or persistence failed

- **WHEN** the grant, discovery, prior attempt, source configuration or owner changed after preview, or a write fails
- **THEN** the gateway publishes no partial plan and requires fresh review after a conflict

### Requirement: The selected Grok source owns the pool

The gateway SHALL persist one reviewed source choice per provider across requests. Grok setup, sync, discovery and Responses routing SHALL use this choice. Managed access MUST require explicit assignment to that ID and current per-account support. Disabling or deleting the choice MUST NOT grant another source its traffic. Existing manual configurations without a binding SHALL retain legacy routing until explicit adoption.

#### Scenario: A manual source is selected from two candidates

- **WHEN** an operator adopts the second candidate and the first also claims the same public name
- **THEN** only an explicitly assigned key for the second source can list and use the managed model, and the original source IDs and assignments remain intact
- **AND** subsequent account syncs use the selected source

#### Scenario: A selected source is disabled or removed

- **WHEN** the confirmed source is disabled or deleted
- **THEN** neither discovery nor dispatch can silently switch to another source or a Codex account
