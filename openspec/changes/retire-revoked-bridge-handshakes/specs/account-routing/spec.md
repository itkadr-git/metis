# Spec Delta

## ADDED Requirements

### Requirement: Access-token handshake rejection retires the selected bridge credential

During Responses WebSocket setup, a structured permanent code proving the stored access token is unusable MUST trigger guarded routing quarantine even when the external status is sanitized to 502. The bridge MUST release the account lease and exclude that credential. An undispatched movable request MAY select a replacement; a hard-required response, turn-state or file owner MUST fail closed on the original sanitized error.

#### Scenario: Refresh-warning account is rejected during initial bridge connection

- **GIVEN** account A is `reauth_required` only because its refresh token was invalidated
- **AND** its stored access token has not otherwise been proven unusable
- **WHEN** A's initial HTTP bridge handshake returns external 502 with structured `token_revoked`
- **THEN** A's unchanged credential generation is CAS-upgraded to the routing-blocked `token_revoked` reason
- **AND** A is excluded from that request and later independent selections
- **AND** a movable first turn selects a healthy replacement and dispatches its upstream body exactly once

#### Scenario: Hard-owned continuation cannot cross accounts

- **GIVEN** a bridge request requires account A as its response, turn-state or file owner
- **WHEN** A's connection setup returns a structured access-token revocation
- **THEN** the request fails closed with the original sanitized error
- **AND** no replacement account receives the connection or response body

### Requirement: Bridge handshake health settlement preserves routing invariants

The bridge MUST NOT infer access-token revocation from a generic 502, transport failure or refresh-token warning alone. For keyed connections, guarded reason-only quarantine MAY be published immediately, but full account-health writes MUST wait for confirmed API-key reservation settlement and MUST be drained exactly once.

#### Scenario: Reservation settlement precedes full health settlement

- **GIVEN** a keyed bridge connection has an unsettled API-key usage reservation
- **WHEN** a selected credential is rejected with a routing-blocked permanent code
- **THEN** the guarded routing quarantine is published immediately
- **AND** the full account-health write is drained once after reservation settlement
- **AND** an unconfirmed settlement does not apply the deferred health write

#### Scenario: Generic connection failures retain their existing behavior

- **WHEN** connection setup returns a generic 502 or a confirmed pre-dispatch transport error without a routing-blocked permanent code
- **THEN** the bridge does not classify it as access-token revocation
- **AND** existing transport failover, refresh recovery and error behavior remain in effect
