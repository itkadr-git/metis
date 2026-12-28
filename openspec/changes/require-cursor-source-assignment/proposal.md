# Proposal

## Why

Adding the first Cursor source currently makes its models eligible for existing keys without source restrictions. This can spend a new provider's allowance without a deliberate grant by the operator.

## What Changes

- **BREAKING**: Require a scoped client key explicitly assigned to the Cursor source for discovery and both HTTP Responses paths. Clearing assignments removes access even if the allowlist still names the model.
- Keep dashboard discovery separate from client permissions and preserve the behavior of other sources.
- Enforce the same rule before acquiring a Cursor grant, including when a caller omits its source scope.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `model-source-routing`: require an explicit Cursor source grant for discovery and execution.
- `model-catalog-compat`: identify Cursor as a Responses-only source in the client catalog.
- `frontend-architecture`: describe opt-in sources accurately in API-key forms.

## Impact

Client catalog, shared source selection, refusal handling and Cursor serving. No schema, new settings, background jobs or automatic API-key edits.
