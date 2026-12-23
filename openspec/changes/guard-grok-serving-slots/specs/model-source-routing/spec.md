## ADDED Requirements

### Requirement: Grok dispatch excludes occupied accounts per worker

Both Grok Responses formats SHALL claim one available provider-account identity per upstream attempt on a worker. Eligibility MUST require active, unexpired credentials outside cooldown and, for managed sources, a current grant confirming the mapped model. Selection SHALL exclude occupied identities before decryption and retain fair ordering among free candidates. An account claim is independent of the source concurrency limit.

#### Scenario: Another eligible account is available

- **WHEN** a Grok request is still open and another arrives for a supported model
- **THEN** only an eligible free account may serve it, even when the requests use different models, keys, routes or formats

#### Scenario: All eligible accounts are occupied

- **WHEN** every otherwise eligible Grok identity is in use
- **THEN** the gateway returns `503 model_source_busy` with `Retry-After: 1`, releases the key reservation and source admission, and records one local refusal without opening a relay or changing health
- **AND** when no eligible identity exists at all the response remains `503 grok_no_active_account`

### Requirement: Only the current Grok lease can free its account

A worker SHALL release an exclusive claim on every completion, failure and cancellation, including interrupted acquisition, a failed open, transport teardown before iteration and failure of a conditional reauthorization write. A delayed or repeated release MUST NOT free a newer lease. Upstream use MUST end before the account becomes available again.

#### Scenario: The caller leaves before or during a response

- **WHEN** the relay closes after the client disconnects
- **THEN** a healthy account can serve the next request, without a cooldown or leaked claim

#### Scenario: Direct close during partial consumption

- **WHEN** a caller closes the transport after the first frame while retaining the body iterator
- **THEN** the account becomes available after relay teardown without waiting for garbage collection, and closing the old iterator later cannot free a subsequent claim

#### Scenario: Eligibility changes while a request waits for egress

- **WHEN** an account is paused, removed, requires reauthorization, expires, changes credential generation or loses the mapped model before the post-egress eligibility check
- **THEN** the gateway MUST refuse the stale lease with `503 grok_account_changed` before opening the relay, release its claim and reservation without penalizing the account and allow a fresh request to select again
- **AND** a store failure during initial selection or the final check SHALL return `503 model_source_lookup_unavailable` without exposing store details, opening a relay or penalizing an account

#### Scenario: An old lease settles again

- **WHEN** a late release arrives after the same account has been acquired again
- **THEN** the replacement lease retains exclusive use until its own settlement
