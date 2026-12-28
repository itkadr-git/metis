## ADDED Requirements

### Requirement: Explicit account scope bounds hard-owner recovery

When sticky selection returns `hard_affinity_saturated` for a resolved hard owner outside the request's explicit account assignment, HTTP Responses, HTTP bridge and direct WebSocket callers SHALL skip capacity recovery for that selection. They SHALL preserve the existing failure code, neither dispatch to a substitute nor mutate ownership, and SHALL NOT expose the owner ID. A scope mismatch SHALL remain distinct from the caller's retry exclusions.

#### Scenario: An assigned key cannot use the legacy owner

- **WHEN** a Codex goal restart resolves a legacy session owner outside the request's assigned accounts
- **THEN** selection fails on the first attempt without a capacity wait, upstream call or change to the original binding

#### Scenario: Explicit turn state resolves an unassigned account

- **WHEN** a hard turn-state mapping resolves an account outside the request's explicit assignment
- **THEN** the caller receives the hard-affinity failure without waiting for that account to recover

#### Scenario: A permitted owner has a temporary outage

- **WHEN** the owner is temporarily unavailable, within the explicit assignment or unrestricted, and the caller did not exclude it
- **THEN** the existing recovery window remains available and selection retains the owner
