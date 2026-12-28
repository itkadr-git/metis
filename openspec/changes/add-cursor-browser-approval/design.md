# Design

## Context

The existing server verifies the Cursor personal user ID, exchanges the key and checks period usage before the first database write. [Cursor's TypeScript SDK](https://cursor.com/docs/sdk/typescript#cursorauth) provides a browser authorization URL and waits for confirmation. The current Python client accepts a personal key but has no browser approval API.

## Goals / Non-Goals

Let the operator approve a personal credential directly with Cursor. Retain the existing manual method. Do not collect login passwords or MFA codes, listen for public callbacks, modify client permissions, or run models as a side effect of signing in.

## Decisions

- Use a pinned official SDK with `openBrowser: false`, `onLoginUrl`, `store: null`, a named expiring personal key and cancellation. The helper is private to the server. No secret in process arguments, files, shell, environment, request query strings or diagnostics. Launch on explicit start only, with a minimal environment, bounded pipe messages and an owned shutdown. Keep the provider's notices with the installed package.
- Register `POST /api/provider-accounts/cursor/auth/{start,poll,cancel}` with the same preset administrator and write gates as import. Start accepts an empty object, returns `{flowId, verificationUrl, intervalSeconds, expiresInSeconds}`; poll and cancel accept `{flowId}`. Poll returns `{status:"pending"}` or `{status:"success",result:<existing CursorAccountOnboardResponse>}`. Cancel returns `{status:"cancelled"}`. Terminal failures use fixed dashboard error envelopes; unknown, expired and foreign flows share `cursor_flow_not_found`. One waiting attempt per operator session, bounded total, no durable flow state.
- A valid poll takes the approved credential once for verification. A cancelled, expired or abandoned attempt cannot persist a new account during verification. The boundary is entry to the committed store operation; cancellation past it cannot report success. A pending attempt has no background database session. Reuse normal personal owner checks and onboarding audit. Abort without retries when the provider cannot verify identity.
- The shared dashboard component offers a primary browser button and manual key import. Only the initiating component holds the transient link; validate the URL, use an explicit secure link with no referrer and account for popup blockers. Cancel on switch, unmount or explicit cancellation. Avoid replay, stale status and credential cache entries.

## Risks / Trade-offs

- SDK or network unavailable → fixed actionable error and independent manual method. Missing helper does not prevent server startup.
- An SDK-created key can outlive a closed browser → inform the owner that Cursor creates a personal key and that revocation is via its dashboard. Keep waits short and keep the SDK file store disabled.
- Process-local attempts are lost on restart → explicit new attempt; polling another replica cannot claim the flow. Production checks require owner approval on the deployed application.

## Migration Plan

No schema migration. Package the pinned runtime and helper with the candidate; validate the helper offline, use loopback fixtures for end-to-end testing and obtain rollout approval separately. Revert to the previous approved image if necessary.
