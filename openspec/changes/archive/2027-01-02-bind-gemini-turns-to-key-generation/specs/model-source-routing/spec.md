## ADDED Requirements

### Requirement: Gemini turns belong to one client key generation

Internal Gemini dispatch SHALL bind a selected turn to the current client credential generation as well as its key ID and access policy. Replacing the credential MUST invalidate the old selection at the next authorization check, even with identical assignments. Signed continuations, local conversation observations and image verification MUST be isolated by generation. The generation MUST stay private.

#### Scenario: Key rotation during model lookup

- **WHEN** the key is regenerated while Gemini model metadata is being retrieved
- **THEN** the adapter refuses the old turn before transmitting the conversation, releases the unused reservation and returns capacity

#### Scenario: Key rotation during settlement

- **WHEN** the key is regenerated after settlement commits and before publication
- **THEN** the client receives one failure without a successful terminal or signed call and the original debit stands exactly once

#### Scenario: A replacement key uses the same session

- **WHEN** the replacement credential retains the same key ID, assignments, project, model and session
- **THEN** the old signed step cannot be replayed and image reading, generation and editing each require fresh evidence
- **AND** a permitted fresh turn starts a distinct local conversation while retaining provider-reported cache usage
