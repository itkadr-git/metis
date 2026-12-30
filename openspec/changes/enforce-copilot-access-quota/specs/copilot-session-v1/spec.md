# Spec Delta

## ADDED Requirements

### Requirement: Session token providers reload the current grant

Every Copilot session token-provider invocation SHALL reload the account by owner and SHALL recheck lifecycle and access-token expiry before decrypting the current token. A revoked, ownerless or expired grant MUST NOT produce a token. A later valid reauthentication MAY restore access only with the newly stored token; stale ciphertext MUST NOT be reused. One user's revoked grant MUST NOT affect another user's session.

#### Scenario: Revocation stops A while B continues

- **GIVEN** users A and B have active Copilot sessions
- **WHEN** A's account leaves the active lifecycle and A and B each request a turn
- **THEN** A is refused before resume or send and B continues normally

#### Scenario: Reauthentication replaces the callback token

- **GIVEN** a session whose owner reauthenticates with a rotated access token
- **WHEN** the next token-provider invocation resolves credentials
- **THEN** it returns the rotated token with the current expiry and never the previous token

### Requirement: Model work uses current user quota

Create and turn operations SHALL call `account.getQuota` with the current user's GitHub token before create or resume. Unlimited or non-exhausted included premium-interactions quota MAY proceed. Finite exhaustion MUST stop session work when usage is disallowed. Missing premium-interactions data is unknown, not zero.

#### Scenario: Available quota permits work

- **GIVEN** the authenticated user has available included premium-interactions quota
- **WHEN** the user creates a session or requests a turn
- **THEN** the adapter checks quota with that user's token before session work

### Requirement: Copilot paid overage and quota failures fail closed

Provider-enabled overage MUST NOT be used. Exhausted finite quota MUST be refused before create, resume or send when overage is allowed. Quota unavailability MUST return a distinct safe error without session work and MUST NOT be reported as exhaustion.

#### Scenario: Exhausted quota cannot trigger overage

- **GIVEN** the authenticated user has exhausted finite premium-interactions quota and the provider permits overage
- **WHEN** the user creates a session or requests another turn
- **THEN** the operation is refused before create, resume or send and no overage is attempted

#### Scenario: Quota outage is not exhaustion

- **GIVEN** the quota RPC cannot return a reading
- **WHEN** the user requests model work
- **THEN** the adapter returns `copilot_quota_unavailable` without session work and does not claim that quota is exhausted
