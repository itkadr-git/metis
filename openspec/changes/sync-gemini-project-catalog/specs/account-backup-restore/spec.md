# Spec Delta

## ADDED Requirements

### Requirement: Restored Gemini grants require matching catalog evidence

A restore replacing the Gemini access grant SHALL invalidate the local inventory even if project and refresh timestamp are unchanged. Verification rollback MUST reinstate the original evidence only if the matching synchronization is still current. Identical grants and unrelated accounts MUST retain their confirmations.

#### Scenario: An existing account receives a different Gemini grant

- **WHEN** a restore replaces the access credential within the same project and timestamp
- **THEN** the old inventory stops authorizing requests until fresh discovery
- **AND** a verification failure followed by compensation restores the original grant and its matching evidence
