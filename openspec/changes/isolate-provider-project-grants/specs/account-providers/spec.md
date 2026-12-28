## ADDED Requirements

### Requirement: Provider model access is scoped to the current project

A project-scoped catalog lookup or selection SHALL require the requested project as well as the existing provider, account and grant checks. A change to the stored project MUST invalidate the old identity's model confirmation and pending synchronization in the same transaction. Lease revalidation, pinned ownership, credential rotation and sign-in rejection MUST compare the original project, including a missing project.

#### Scenario: An account changes projects

- **WHEN** a provider account switches from one project to another, gains a project or loses its project
- **THEN** its previous model proof SHALL stop authorizing requests until a fresh successful observation
- **AND** an old lease SHALL fail revalidation and conditional writes, even without a model filter

#### Scenario: The caller selects a project

- **WHEN** two projects offer different inventories or a permitted account is outside the requested project
- **THEN** discovery and selection SHALL use only the intersection of the project and permitted account scope
- **AND** a blank project constraint SHALL grant no access

#### Scenario: Concurrent and repeated project stamps

- **WHEN** two probes try to change the same credential generation from the same prior project
- **THEN** a delayed stamp SHALL NOT replace a different winning project
- **AND** a repeat of the winning stamp SHALL preserve its catalog evidence
