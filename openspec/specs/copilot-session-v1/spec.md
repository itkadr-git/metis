# Copilot session v1 Specification

## Purpose

Define owner-scoped SDK sessions, their second turns, explicit tools and cancellation.

## Requirements

### Requirement: Copilot sessions are durably owned

A Copilot session SHALL bind its public UUID to one provider account and one dashboard owner, model and lifecycle. Every create, resume, model-list, turn and cancel operation SHALL recheck the owner, account lifecycle and access-token expiry. Another dashboard user or a cancelled session MUST be refused before any SDK or runtime call.

#### Scenario: Second turn resumes only the owner session

- **GIVEN** user A created a Copilot session
- **WHEN** A sends a second turn and user B attempts the same session
- **THEN** A's session is resumed and B is refused without a runtime call

#### Scenario: Expired access cannot resume

- **GIVEN** a session whose account access token expired or whose owner changed
- **WHEN** a new turn is requested
- **THEN** it is refused before token decryption or runtime work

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

### Requirement: Copilot session metrics replace cumulative snapshots

After a valid assistant response, the adapter SHALL read `session.usage.getMetrics` before stopping the runtime and SHALL replace the stored session snapshot with its cumulative token, cache, premium-request and nano-AIU values. It MUST NOT add a cumulative snapshot to previous totals. The observation time, owner, account and model SHALL remain bound to that session. Missing values SHALL remain null and SHALL NOT be presented as zero or currency.

#### Scenario: Second turn does not double-count usage

- **GIVEN** a session whose first metrics snapshot reports 100 input tokens
- **WHEN** the second snapshot reports 200 cumulative input tokens
- **THEN** the stored session reports 200 input tokens rather than 300 and records the new observation time

#### Scenario: Metrics outage does not repeat model work

- **GIVEN** an assistant response whose metrics RPC fails
- **WHEN** the turn completes
- **THEN** the prompt is sent once, the turn count increases once, previous metrics remain stored and the response carries `copilot_usage_unavailable`

### Requirement: Owner usage is readable without restoring model access

`GET /api/provider-accounts/copilot/usage?accountKey=...` SHALL return only sessions belonging to the authenticated owner and account, with per-session timestamps, turn counts, safe errors and metrics. Aggregate fields SHALL sum known values and SHALL be null when no observation exists. The read SHALL require ownership but SHALL NOT require an active or unexpired grant and SHALL NOT invoke the SDK, restore access or expose prompts, content or credentials.

#### Scenario: Revocation preserves history but not new work

- **GIVEN** an owned session with recorded usage whose account is later revoked
- **WHEN** the owner reads usage and attempts another turn
- **THEN** usage remains available without an SDK call and the new turn is refused

#### Scenario: Another owner receives no usage

- **GIVEN** sessions owned by users A and B
- **WHEN** B requests A's account usage
- **THEN** B receives safe not-found and no session or aggregate data from A

### Requirement: SDK sessions use explicit authentication and tools

The adapter SHALL use `mode: empty`, per-session GitHub token providers and only explicitly registered tools. It MUST NOT use ambient CLI authentication, a shared service token, BYOK, ambient filesystem tools or skills. Token plaintext SHALL NOT enter logs, API responses or audit details.

#### Scenario: Custom marker tool is approved and observable

- **GIVEN** a session with the custom `echo_marker` tool
- **WHEN** the agent requests the marker with a unique value
- **THEN** only that tool receives an approval decision and its exact result is returned

### Requirement: Copilot session cancellation is terminal and single-owner

Cancellation SHALL abort the current turn, delete the SDK session and mark the durable session cancelled. Repeated cancellation SHALL be idempotent and MUST NOT recreate or resume the session. A different user SHALL receive safe not-found.

#### Scenario: Owner cancels a session

- **WHEN** the owner cancels the session
- **THEN** abort and delete happen once, the durable state is cancelled and a later turn is refused before runtime work

### Requirement: Model and turn results stay user-scoped

Model catalogs and turn results SHALL use the authenticated account's token and return only public model IDs, public content and non-secret lifecycle facts. No other user's catalog, session, token or usage metadata is exposed.

#### Scenario: Two users receive independent catalogs

- **GIVEN** users A and B have different Copilot entitlements
- **WHEN** each lists models
- **THEN** each response uses that user's token and contains only that user's public model IDs
