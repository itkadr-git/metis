## ADDED Requirements

### Requirement: Gemini Code Assist account setup

Metis SHALL resolve a Gemini provider account through the official Cloud Code `v1internal:loadCodeAssist` operation before generation. It SHALL reuse a verified persisted project id and, when required, run the tier-appropriate `onboardUser` operation with bounded long-running-operation polling. Gemini project and tier state SHALL NOT be borrowed from Antigravity or inferred from a Google identity alone.

#### Scenario: Existing managed project is reused

- **GIVEN** an ACTIVE Gemini account whose `loadCodeAssist` response has a current tier and managed project
- **WHEN** a model request is prepared
- **THEN** that project is used in the Code Assist envelope without another onboarding operation

#### Scenario: Free-tier account requires onboarding

- **GIVEN** an eligible account with the default free tier and no current project
- **WHEN** setup runs
- **THEN** `onboardUser` omits a user-defined project, its operation is polled within a fixed bound, and only the verified returned project is persisted

### Requirement: Gemini credential rotation

On an expired or rejected access token, Metis SHALL refresh through the Gemini CLI Google grant at most once and retry the failed upstream operation at most once. A successful rotation SHALL use the pool's conditional persistence with the upstream expiry fact; a rejected durable refresh credential or a second credential rejection SHALL move the account to reauthentication. Tokens and upstream response bodies SHALL NOT appear in logs or client errors.

#### Scenario: Expired access token is rotated

- **WHEN** the first Code Assist operation rejects the stored access token and the durable refresh token succeeds
- **THEN** the retry uses the fresh access token, the returned expiry is persisted compare-and-set, and the account remains ACTIVE

### Requirement: Gemini native generation transport

Metis SHALL provide `generateContent` and `streamGenerateContent?alt=sse` through the pinned Cloud Code host using the Gemini CLI outer request and wrapped response envelopes. The transport SHALL parse fragmented CRLF/LF SSE, comments and multi-line data, bound frames, total bytes, idle gaps and total duration, and close the response on completion, failure, cancellation and early consumer exit.

#### Scenario: Fragmented stream completes

- **GIVEN** a successful upstream SSE response split across arbitrary network chunks
- **WHEN** wrapped Gemini responses arrive
- **THEN** ordered generation events and available usage are emitted, and normal EOF closes the response

#### Scenario: Truncated stream is not complete

- **WHEN** the upstream closes without a valid terminal generation result or after a malformed required event
- **THEN** the adapter reports a fixed upstream failure instead of synthesizing a successful completion

### Requirement: Gemini Responses translation

Metis SHALL translate supported Responses history in order, instructions, text and inline image parts, function declarations, function calls and function results into native Code Assist fields. It SHALL project text, function calls, finish state and usage into canonical streaming and non-streaming Responses results without silently flattening structured input.

#### Scenario: Multi-turn image and tool request

- **GIVEN** a supported Responses request containing instructions, prior user/assistant turns, an inline image and function tools
- **WHEN** the request is forwarded
- **THEN** the upstream receives corresponding `systemInstruction`, ordered `contents`, `inlineData` and native tool declarations

#### Scenario: Unsupported hosted capability is refused

- **WHEN** a Gemini-owned request contains an unsupported hosted tool, remote file/conversation reference or remote compaction
- **THEN** a typed client error is returned before an account is acquired, with no silent omission

### Requirement: Gemini subscription model-source serving

Metis SHALL serve public `gemini/<slug>` models through enabled, assigned `gemini_subscription` sources on streaming and non-streaming Responses routes. The source SHALL carry a mandatory `upstream_model` mapping and no source API key; credentials SHALL live in Gemini provider accounts. Missing mappings SHALL fail closed before account use.

#### Scenario: Streaming request uses the selected Gemini account

- **GIVEN** an enabled assigned source and an ACTIVE Gemini provider account
- **WHEN** a streaming request names its public `gemini/<slug>` model
- **THEN** only the mapped upstream model reaches the Code Assist envelope and canonical Responses SSE is returned with usage

#### Scenario: Non-streaming request uses native generation

- **WHEN** a non-streaming request names the same public model
- **THEN** native `generateContent` is used and one complete Responses JSON object is returned

### Requirement: Gemini source ownership isolation

Gemini-owned models SHALL NEVER reach ChatGPT subscription accounts or another provider's provider-account pool. Unknown, disabled and unassigned Gemini models SHALL receive the same 404, 503 and 403 ownership semantics as other subscription sources, and WebSocket attempts SHALL bounce to the HTTP transport for the specific outcome.

#### Scenario: No Gemini account does not spend a foreign account

- **GIVEN** no ACTIVE Gemini account and ACTIVE accounts of other providers
- **WHEN** a Gemini-owned model is requested
- **THEN** the fixed empty-Gemini-pool response is returned and no foreign account is leased or health-affected

### Requirement: Gemini serving health settlement

Every acquired Gemini lease SHALL settle exactly once. Success credits the account; bounded credential failure applies reauthentication; rate-limit and quota responses cool the selected account; request-shape and safety refusals release it; transport, protocol and deadline failures follow the transient health policy; client departure never demotes it.

#### Scenario: Client cancellation is account-neutral

- **WHEN** a client cancels while a Gemini response is open
- **THEN** upstream resources close and the lease settles release-equivalently without a cooldown or state change

### Requirement: Gemini source configuration and catalog

The dashboard SHALL create and edit `gemini_subscription` sources using `gemini/<public-id>=<upstream-model-id>` mapping lines, the pinned Code Assist default base URL, no source API key field and localized operator-facing strings. Enabled source models SHALL appear in `/v1/models` and the Codex catalog under the same API-key source assignment rules as other source models.

#### Scenario: Operator edits a Gemini mapping

- **WHEN** an operator changes the upstream model of an existing public Gemini model and saves
- **THEN** the new mapping is used on the next request, unrelated model metadata survives, and catalog output retains the public id
