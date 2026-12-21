## ADDED Requirements

### Requirement: Active serving leases guard credential rotation

The provider store SHALL atomically persist refreshed access credentials, expiry and refresh time only for the still-active credential generation held by the lease. It SHALL preserve the previous refresh token when omitted and SHALL keep account metadata unchanged. The pool SHALL return a replacement lease on success and no lease when the guard fails.

#### Scenario: An authorized refresh replaces the serving generation

- **GIVEN** an active serving lease and a successful refresh result
- **WHEN** the replacement credentials are committed
- **THEN** the new tokens are persisted encrypted and only the replacement generation can report auth rejection

#### Scenario: A stale lease cannot overwrite an operator change

- **GIVEN** a lease whose account was paused, reimported, or rotated
- **WHEN** a refresh result is submitted with that lease
- **THEN** the store writes nothing and the pool returns no replacement lease
