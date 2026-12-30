# Design

## Context

The Responses WebSocket client deliberately sanitizes handshake failures to an external 502 while retaining the structured upstream error code. HTTP bridge session creation handles confirmed pre-dispatch transport failures and outer-status 401 refresh recovery, but a `token_revoked` handshake fits neither branch. The existing terminal-stream regression does not exercise this earlier failure point.

## Goals / Non-Goals

Retire only credentials explicitly rejected during connection setup and let a movable first turn select a replacement. Preserve account-owned continuity and the distinction between a refresh-token warning and an access token known to be unusable. Do not classify every 502 as an authentication failure or make every `reauth_required` account ineligible.

## Decisions

- Extend the existing HTTP bridge pre-dispatch failover decision with a narrow predicate: connection-phase error plus a permanent code that proves access-token routing must stop.
- Release the selected account lease before health work. For a movable request, exclude the account, clear soft preference and permit sticky reallocation. For a required owner, retain the original sanitized failure and never select a replacement.
- Reuse `quarantine_permanent_failure` for credential-generation-checked local and persisted routing quarantine. Reuse `_handle_proxy_error` for full health classification when no unsettled API-key reservation exists.
- When settlement is pending, publish the guarded reason-only quarantine immediately and queue the full health write on the existing lifecycle. Drain it only after reservation settlement is confirmed, with the same single-owner cleanup as other deferred keyed health writes.

## Risks / Trade-offs

- A structured permanent access-token code is treated as authoritative even when its external handshake status is 502. Message text and generic transport 502 responses do not trigger this path.
- Rejected soft sessions may move to another account, but `previous_response_id`, file ownership and other hard affinity remain fail-closed. No response body is replayed because this path is restricted to connection setup.
