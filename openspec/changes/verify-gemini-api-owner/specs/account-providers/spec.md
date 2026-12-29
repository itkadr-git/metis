## ADDED Requirements

### Requirement: Gemini API owner consent is bound to one initiating session

An internal Gemini API owner flow SHALL use the deployment's own Google web client, a fixed HTTPS callback, PKCE S256, state and nonce. It MUST bind a selected project and optional expected Google subject to a bounded, single-use attempt belonging to one initiating session. A callback MUST NOT choose or replace the project, client or subject.

#### Scenario: An operator starts an owner check

- **WHEN** the server has a valid client, session binding and selected project
- **THEN** it returns a Google consent URL without a client secret, verifier, session identifier, subject or project parameter
- **AND** missing configuration, an invalid project and exhausted pending capacity fail before provider I/O

#### Scenario: A callback arrives more than once or in another session

- **WHEN** the session or state is wrong, the attempt has expired, or an earlier callback already claimed it
- **THEN** the callback fails before exchange and a different session cannot consume the valid attempt
- **AND** a matched denial, failed exchange or cancellation requires a fresh attempt

### Requirement: Gemini owner proof requires a signed identity for the same grant

The internal exchange SHALL use fixed Google endpoints, a permitted egress path, bounded responses, no redirects and a deadline. It MUST verify the ID token signature, issuer, audience, freshness, nonce, subject and access-token binding. It SHALL require a time-limited bearer grant, refresh token and exactly the requested scopes. It MUST keep credentials and diagnostics out of errors and rendered results.

#### Scenario: The owner consents

- **WHEN** Google returns a valid grant and signed identity for the initiating application and attempt
- **THEN** the internal result carries the verified subject, selected project and expiring grant with only a verified email as optional metadata
- **AND** the proof alone neither writes an account nor approves project costs, opens a model route or calls the model service

#### Scenario: The owner or grant cannot be verified

- **WHEN** the owner differs from the expected subject, or an identity, scope, token, endpoint response or egress check fails
- **THEN** no candidate is returned, the caller receives a fixed reason and the authorization code is never retried
