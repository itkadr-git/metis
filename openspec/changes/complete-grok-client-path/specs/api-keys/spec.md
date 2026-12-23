## ADDED Requirements

### Requirement: Source assignment changes can be conditional

A key PATCH with `expectedSourcePolicy` SHALL require an explicit `assignedSourceIds` array and compare the prior scope flag, assigned IDs, allowed models, enforced model and active state atomically with the update. A mismatch SHALL return `409 source_policy_changed` without applying any field. A successful write SHALL invalidate the key cache. Legacy PATCH requests retain their existing semantics.

#### Scenario: An assignment changes during review

- **WHEN** another operator changes the assigned sources after a preview
- **THEN** applying the stale preview fails and retains all current assignments and settings

#### Scenario: Distinguish an empty restriction from unrestricted access

- **WHEN** the current key is scoped to no remaining sources and the preview assumes unrestricted access
- **THEN** the conditional update fails even though both ID lists are empty

#### Scenario: Add one source and subsequently clear the scope

- **WHEN** a current preview adds a source to the existing set
- **THEN** later discovery reflects the complete new set and other restrictions continue to apply
- **AND** an explicit empty replacement with a matching preview removes the source restriction
