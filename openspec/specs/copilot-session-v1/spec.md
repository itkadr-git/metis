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

### Requirement: Resume failure before prompt submission is retryable

If Copilot session resume fails before prompt submission, the adapter SHALL return `copilot_resume_unavailable`, SHALL NOT send a prompt, abort or delete the session, or increment its turn count. The owned session SHALL remain active so a later resume can proceed without duplicating a user message. Application authorization errors SHALL retain their existing response.

#### Scenario: Resume recovers without duplicate work

- **GIVEN** an active owned session whose next resume raises a connection error
- **WHEN** the turn is attempted and a later resume succeeds
- **THEN** the failed attempt sends no prompt and leaves the session active, and the later attempt sends it once and records one turn

### Requirement: Unconfirmed send disables the session without replay

After prompt submission begins, an SDK exception SHALL produce `copilot_turn_unconfirmed`. The adapter SHALL attempt abort and deletion independently, then mark the owned session cancelled with that error even if cleanup fails. It SHALL NOT replay the prompt, increment the turn or replace usage. Later turns SHALL stop before runtime work; repeated cancellation SHALL NOT resume.

#### Scenario: Cleanup failure cannot revive an unconfirmed turn

- **GIVEN** a session whose send raises a connection error and whose abort also fails
- **WHEN** the failure is settled
- **THEN** deletion is still attempted, durable state is cancelled with `copilot_turn_unconfirmed`, no turn is added and a later turn cannot resume the session

### Requirement: Owner usage exposes terminal lifecycle without content

Owner session usage SHALL include the durable lifecycle `state` alongside the existing safe error, timestamps and metrics. It SHALL NOT include prompt or assistant content. An unconfirmed session SHALL be distinguishable from an active or normally cancelled session without claiming that the remote turn succeeded or failed.

#### Scenario: Unconfirmed history remains explicit

- **WHEN** the owner reads usage after an unconfirmed send
- **THEN** the session reports `state=cancelled` and `lastError=copilot_turn_unconfirmed` with its previous metrics and no content

### Requirement: Packaged Copilot runtime starts without downloading itself

The Copilot runtime image SHALL include the SDK-compatible wrapper, native in-process library and runtime assets before startup. `COPILOT_CLI_PATH` SHALL select that bundle and automatic runtime downloads SHALL be disabled. Constructing and starting the default client with `mode=empty` SHALL NOT require network access, ambient credentials or a writable SDK download cache.

#### Scenario: Real runtime starts offline

- **GIVEN** the candidate image with no network, provider token or ambient login
- **WHEN** the default Copilot client is constructed, started, pinged locally and stopped
- **THEN** construction does not attempt a download, local ping succeeds and shutdown completes without a model request

### Requirement: Both runtime image variants carry the same Copilot boundary

Standard and distroless Docker builds SHALL provision the runtime with the SDK-pinned `download-runtime --in-process` mechanism and verified release checksums. The final image SHALL contain the complete bundle rather than builder caches or account state. A missing compatible bundle SHALL fail explicitly instead of silently downloading another version.

#### Scenario: Docker packaging remains pinned

- **WHEN** either Dockerfile is inspected or built
- **THEN** the SDK downloader runs only in a build stage, the complete bundle is copied into the runtime and `COPILOT_SKIP_CLI_DOWNLOAD=1` prevents a later fallback download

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

### Requirement: Owner operations start the authenticated SDK client before RPC

Each authorized model-list, create, turn or cancellation operation SHALL start its own client with automatic CLI login disabled before using RPC or session methods. Only catalog clients SHALL receive the owner's token at client scope. Sessions SHALL keep the existing token provider. Construction or startup failure SHALL return `copilot_runtime_unavailable` before session work, while a failed quota RPC SHALL retain `copilot_quota_unavailable`.

#### Scenario: An owner checks quota on a cold client

- **WHEN** a session is created or resumed for a turn
- **THEN** the connected client checks that owner's quota before any session work
- **AND** a failed connection sends no prompt and creates no durable session
- **AND** both create and resume explicitly allow only `custom:echo_marker` in the SDK tool filter

#### Scenario: An owner requests the catalog

- **WHEN** an authorized owner lists models
- **THEN** the default factory accepts that owner's credential, disables ambient login and returns only public model IDs
- **AND** a failed catalog call returns `copilot_catalog_unavailable` without SDK diagnostics

### Requirement: Copilot session grants require over an hour of remaining lifetime

A token with a known positive remaining lifetime of at most 3600 whole seconds SHALL cause session creation, turn and cancellation to return `409 copilot_access_renewal_required` before starting the SDK. The session callback SHALL enforce the same minimum without extending the grant. Expired grants SHALL retain the existing expiry error. Catalog and usage reads SHALL keep their existing authorization rules.

#### Scenario: An existing grant approaches expiry

- **WHEN** an owner's active grant reaches the session lifetime threshold
- **THEN** the next session operation requests renewal without quota or session work, the callback withholds the token and owner usage remains readable

### Requirement: SDK teardown preserves confirmed outcomes

The adapter SHALL attempt to stop every constructed client including after failed startup. If graceful shutdown fails, it SHALL attempt force-stop without exposing private exceptions, masking the original failure, discarding a confirmed result or replaying a prompt. An SDK cancellation failure SHALL return `copilot_cancel_unavailable` without claiming durable cancellation.

#### Scenario: A turn completes but shutdown fails

- **WHEN** the SDK returns an assistant response and then raises during shutdown
- **THEN** the adapter attempts force-stop, returns the answer and records the turn exactly once

#### Scenario: Cancellation fails before deletion

- **WHEN** cancellation cannot abort the SDK session
- **THEN** the operation returns a safe failure, preserves the existing session state and still attempts cleanup
