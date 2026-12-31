## ADDED Requirements

### Requirement: HTTP bridge enforces account availability at dispatch

After admission and asynchronous preflight, the HTTP Responses bridge MUST check the routing cache immediately before each send, without per-frame database reads. A blocked send MUST NOT dispatch or count as an attempt. Refusing unsent work MUST release the queue slot, admission and API-key reservation while preserving in-flight responses, conversation ownership and the disposition of earlier attempts.

#### Scenario: Operator pauses a queued continuation

- **GIVEN** either HTTP Responses route has an open bridge on A and another eligible account B
- **WHEN** a request with an explicit previous response waits for admission and A becomes unavailable
- **THEN** the request fails with `previous_response_owner_unavailable` before sending to either account
- **AND** after A resumes, retrying the same parent and delta can continue on A

#### Scenario: Operator pauses a cached route

- **WHEN** a request with only a prompt cache key waits on A and A becomes unavailable before dispatch
- **THEN** the bridge reports `preferred_account_unavailable` and returns the request's reservations
- **AND** the refusal alone does not close the existing connection or penalize the account

#### Scenario: Availability changes during final preflight

- **WHEN** a block becomes visible during the last asynchronous ownership check
- **THEN** the bridge refuses the frame before marking a send started, including for a warmup or retry

#### Scenario: Another replica imported the selected account

- **GIVEN** a newly selected account is absent from the local routing snapshot
- **WHEN** a new bridge connection is opened
- **THEN** the bridge may reconcile the missing status once using a bounded committed read
- **AND** a missing row or a newer routing block still prevents dispatch
