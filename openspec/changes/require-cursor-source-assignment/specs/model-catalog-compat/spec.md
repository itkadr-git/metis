## ADDED Requirements

### Requirement: Cursor catalog entries advertise only Responses

The OpenAI-compatible model list and individual model response SHALL identify eligible Cursor models by their public ID, with `protocol: "response"` and `api_types: ["responses"]`. They SHALL NOT advertise Chat Completions or expose the private upstream mapping. The dedicated Codex catalog SHALL retain its existing exclusion of Cursor.

#### Scenario: An assigned client chooses a transport

- **WHEN** a permitted client reads the OpenAI-compatible list and individual item for a streaming Cursor model
- **THEN** the two entries agree on the public ID and Responses protocol and omit source IDs and private model mappings
