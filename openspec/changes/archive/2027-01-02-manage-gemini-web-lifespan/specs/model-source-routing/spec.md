## ADDED Requirements

### Requirement: The application owns the optional Gemini Web registry

When configured with a trusted Gemini Web policy, the application SHALL create one registry per worker lifespan, check admission against process drain and periodically release expired or revoked sessions without overlapping sweeps. Without a policy it MUST NOT start this work. Supplying the policy MUST NOT expose new routes or initiate sign-in.

#### Scenario: An enabled worker runs and restarts

- **WHEN** a configured worker enters its lifespan and receives an authorized client for an imported profile
- **THEN** the registry SHALL serve the existing internal exchanges and reclaim idle withdrawn grants even without another request
- **AND** a later lifespan SHALL use a new registry without inheriting the old generation

#### Scenario: Drain starts during admission or a sweep

- **WHEN** drain begins while a handoff, turn or sweep is active
- **THEN** the worker MUST refuse new work and refuse transfer of a client still awaiting admission
- **AND** shutdown SHALL account for pending handoffs and release each owned client once after the associated turn has released its streams

#### Scenario: Cleanup stalls or fails

- **WHEN** registry teardown exceeds the remaining drain allowance or a client cannot close
- **THEN** the application SHALL report the incomplete cleanup without private details, withhold the clean shutdown marker and continue teardown of other services
- **AND** unfinished work SHALL remain tracked within the existing process exit deadline
