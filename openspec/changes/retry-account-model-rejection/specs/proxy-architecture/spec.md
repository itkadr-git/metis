## ADDED Requirements

### Requirement: Account-scoped model rejection failover

When upstream rejects the requested model for the selected ChatGPT account, the proxy SHALL retry the request on another eligible account when its existing retry and ownership rules allow that movement. The matcher SHALL accept both `invalid_request_error` and `model_not_found` normalized error codes only when the message exactly identifies that account/model rejection.

#### Scenario: Repeated account/model rejection uses the remaining attempts

- **WHEN** two selected accounts receive the same exact account/model rejection in one request
- **THEN** the proxy uses the remaining account attempts instead of stopping after the first replacement
- **AND** a successful third account completes the response normally

#### Scenario: Live model-not-found response

- **WHEN** the selected account receives HTTP 400 with code `model_not_found` and the exact message that the requested model is not supported for that ChatGPT account
- **THEN** the proxy excludes that account and retries on another eligible account
- **AND** unrelated model-not-found errors remain unchanged

#### Scenario: Compact account/model rejection

- **WHEN** an unpinned compact request receives the exact account/model rejection and another account attempt remains
- **THEN** compact processing excludes the rejected account and uses another eligible account
- **AND** a compact request bound by previous-response, turn-state, or file ownership remains on its required owner
