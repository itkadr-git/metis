## ADDED Requirements

### Requirement: First-event account entitlement failures follow model replay limits

With deterministic failover enabled and budget available, HTTP Responses MUST apply pre-acceptance model replay limits to the exact requested-model ChatGPT entitlement message in the first SSE `error` or `response.failed` with `invalid_request_error` or a missing code and type. Only one eligible replacement may receive the movable request. The client MUST receive the last attempted account's result, preserving failure details.

#### Scenario: An eligible second account accepts the request

- **GIVEN** two accounts permitted by the key advertise the requested model
- **WHEN** the first returns HTTP 200 and immediately rejects that exact model without an upstream response ID
- **THEN** the client receives only the second account's result for that model in collected or streamed mode
- **AND** usage is counted once and the first account retains its global health

#### Scenario: Replay is unavailable or unsafe

- **WHEN** there is an upstream response ID, prior output, an owner-bound continuation, disabled deterministic failover or no eligible alternative
- **THEN** the rejection is returned without dispatch to any other account

#### Scenario: A different error or model is named

- **WHEN** the first event reports an ordinary invalid request, a policy denial or a mismatch in the model name or message
- **THEN** the proxy does not use account entitlement replay

#### Scenario: The selected replacement also refuses the request

- **WHEN** the replacement returns its own rejection before acceptance
- **THEN** the client sees that rejection with its own code, message, type and parameter
- **AND** a third account is not selected even if eligible

#### Scenario: Replacement credentials need refreshing

- **GIVEN** the second account requires a credential refresh
- **WHEN** refresh fails or the refreshed attempt is rejected
- **THEN** the client receives the second account's failure without a new account selection
- **AND** the unused reservation and both accounts' slots are released
