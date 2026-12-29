# Spec Delta

## ADDED Requirements

### Requirement: Gemini API sources are scoped to a single project

An internal Gemini API source SHALL be identified by the selected project, support Responses only and use the fixed Gemini API service without source credentials. Explicit configuration SHALL add exact `gemini/<slug>` mappings only for models observed on the current approved account grant. It MUST preserve existing aliases, prices and disabled entries, reject conflicts atomically and leave client assignments unchanged.

#### Scenario: Explicit setup in two projects

- **WHEN** two projects use the same public model name for different confirmed models
- **THEN** each source resolves that name only within its own project and a source belonging to the other project fails validation
- **AND** neither configuration exposes a dedicated connector through generic management or public discovery

#### Scenario: A mapping already exists

- **WHEN** a refresh would reuse an existing public name for a different native model or replace an existing alias
- **THEN** the conflicting setup fails as a unit and keeps operator choices intact

### Requirement: Gemini discovery and dispatch share stored access checks

Internal Gemini discovery and dispatch SHALL use the intersection of explicit project approval, the live account grant and inventory, current key assignments and restrictions, and enabled source mappings. The adapter MUST reload these decisions during dispatch. A stale selection MUST fail without switching projects, sources or accounts. Discovery SHALL return only public names and supported capabilities.

#### Scenario: Access changes during lookup

- **WHEN** a key loses its source assignment, the original owner loses the model or the mapping changes before generation
- **THEN** the conversation is withheld and the claim is released
- **AND** discovery reflects the current permissions and model inventory

#### Scenario: Source access is revoked before completion

- **WHEN** the selected mapping or permission is revoked during a streamed response
- **THEN** the result fails without exposing a signed tool step
