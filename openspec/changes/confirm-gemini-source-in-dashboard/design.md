# Design

## Context

The protected pilot API already separates enrollment from a five-minute, single-use source confirmation. The existing React form discards its attempt after polling and shows the enrollment result alone.

## Goals / Non-Goals

Enable the second decision inside the approved pilot dialog with safe recovery. Keep existing sign-in cancellation and the ordinary assembly's visibility rules. Client key assignment and generation remain separate.

## Decisions

- Hand off the completed flow and the original selection to a short-lived source step. Keep the authorization URL out of this step. Use direct, abortable API calls rather than retaining attempt data in mutation caches.
- Preview once on entry. Validate strict responses and compare all display values with the selected pair. Only a separate, clearly named button can send confirmation. A synchronous in-flight guard prevents duplicate submission. Expire the original window even after refreshing a preview.
- Keep the saved-account outcome independent of setup. Explain recoverable conflicts and retrieve a fresh reference on operator request. On ambiguous delivery, direct the operator to check the source; never replay the write. Localize every state, including narrow-screen controls.

## Risks / Trade-offs

- The worker's deadline starts slightly earlier than the browser's. Treat server expiry as authoritative, including after a refresh.
- Closing an in-flight request can discard the result after the server committed. The UI must not promise a rollback or automatically confirm again.
