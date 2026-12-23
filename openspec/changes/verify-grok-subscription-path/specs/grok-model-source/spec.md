## ADDED Requirements

### Requirement: Managed Grok discovery preserves explicit tool support

A newly provisioned Grok mapping SHALL initialize the combined tools and parallel calls flag only from explicit boolean evidence of parallel function support. Missing, malformed or contradictory declarations MUST NOT opt a model into parallel calls. Repeated discovery MUST preserve an operator's existing mapping.

#### Scenario: An assigned client discovers an explicitly capable model

- **WHEN** a new model advertises parallel function calls and its managed source is assigned to a key
- **THEN** the source, client list, detail and native catalog agree on the enabled capability
- **AND** an unassigned key cannot discover or use it

#### Scenario: Missing evidence and reviewed configuration

- **WHEN** a catalog omits the capability, supplies a string or contradicts parallel support with an explicit tool refusal
- **THEN** new mappings default to disabled tool advertisement
- **AND** synchronizing an existing mapping preserves its operator settings

### Requirement: The managed Grok path works from authorization to client accounting

The gateway SHALL support an explicitly assigned key using the model discovered after a successful device flow, without a manually inserted source. It SHALL retain one source across repeat polls and login renewal, distinguish keys in accounting and cache scope, and reject disabled or revoked access before inference.

#### Scenario: Two clients use the same public name

- **WHEN** assigned clients submit full history and a matching function result over JSON and streaming Responses
- **THEN** each request uses one provider stream and one matching public-model usage record on its own key
- **AND** a WebSocket refusal directs the client to HTTP without invoking either provider
- **AND** revoking one assignment leaves the other client eligible until the source itself is disabled
