## ADDED Requirements

### Requirement: Gemini grants are bound to the exact stored Google subject

Gemini owner selection, source resolution, lease revalidation, conditional grant writes and catalog publication SHALL compare the stored Google subject captured for the grant, including a null subject. A stale operation MUST NOT acquire the changed record, publish a catalog, change its project or credentials or require a new sign-in. The comparison MUST NOT confer ownership or expose the subject in rendered leases or errors.

#### Scenario: An operation crosses a subject change

- **WHEN** only the stored subject changes after a Gemini lease or catalog attempt was prepared
- **THEN** the old selection, validation, synchronization and conditional writes fail even without a model filter
- **AND** a later valid observation for the new subject does not make the old grant usable again

#### Scenario: The subject stays the same

- **WHEN** the current Gemini owner renews credentials or updates a descriptive label
- **THEN** owner comparisons still match the exact subject and enforce the existing grant and project checks
- **AND** other providers keep their existing identity rules
