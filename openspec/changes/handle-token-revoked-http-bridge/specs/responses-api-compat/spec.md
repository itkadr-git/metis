## ADDED Requirements

### Requirement: HTTP bridge handles revoked OAuth tokens

When upstream rejects a pre-created request with `token_revoked`, the HTTP bridge SHALL classify it as an authentication failure and apply the existing bounded auth replay and permanent-failure handling. A repeatedly rejected account SHALL be excluded from subsequent selection when its stored credentials have not been repaired. An eligible replacement account MAY complete an account-neutral replay.

#### Scenario: Repeated token revocation fails over

- **GIVEN** the selected account receives `token_revoked` before any visible response
- **AND** the same account receives `token_revoked` again during its auth replay
- **WHEN** another eligible account is available
- **THEN** the bridge excludes the revoked account and completes the account-neutral request on the replacement
