## MODIFIED Requirements

### Requirement: Restored Gemini grants require matching catalog evidence

A restore replacing the Gemini access grant or changing its exact Google subject SHALL invalidate the local inventory even if project and refresh timestamp are unchanged. An omitted subject on a Gemini row MUST restore as null. Verification rollback MUST reinstate the original evidence only if the matching synchronization is still current. Identical grants and subjects and unrelated accounts MUST retain their confirmations.

#### Scenario: An existing account receives a different Gemini grant

- **WHEN** a restore replaces the access credential within the same project and timestamp
- **THEN** the old inventory stops authorizing requests until fresh discovery
- **AND** a verification failure followed by compensation restores the original grant and its matching evidence

#### Scenario: Only the Gemini owner changes

- **WHEN** a restore adds, removes or changes the Google subject, including a change in case
- **THEN** the previous catalog stops authorizing requests in that transaction
- **AND** a repeated restore cannot reinstate it, while a change to email or display name alone preserves valid evidence

#### Scenario: Owner change is rolled back

- **WHEN** verification fails after replacing the subject
- **THEN** compensation restores the previous subject and its matching confirmation
- **AND** a newer catalog attempt cannot transfer its confirmation to the original owner
