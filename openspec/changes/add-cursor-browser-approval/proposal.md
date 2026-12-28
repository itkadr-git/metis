# Proposal

## Why

The Cursor personal-key form requires operators to create and transfer a credential manually. The provider now offers an interactive login in its official SDK that works with owner approval in the browser and server-side waiting.

## What Changes

- Offer sign-in with Cursor in both account entry points, keeping manual personal-key import available as a separate method.
- Run an isolated, bounded SDK login only on request, with no credential file or external callback listener. Verify the approved grant through the same personal owner and usage checks as manual import.
- Scope flow operations to the initiating administrator, discard late answers, handle cancellation, expiry and shutdown, and protect secrets from API responses, logs, storage and caches.

## Capabilities

### Modified Capabilities

- `cursor-auth-usage`: approved login transport, expiry, ownership checks and one-shot exchange.
- `autologin-console`: browser approval and cancellation in the shared Cursor UI.

## Impact

Adds three dashboard operations under `/api/provider-accounts/cursor/auth`, a pinned Node-based SDK helper to container builds, and UI controls. No schema, password worker, client permissions or model routing changes. Browser access and model/usage acceptance with live credentials are separate release checks.
