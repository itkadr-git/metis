# Design

## Context

The existing Gemini projector produces numbered Responses events and one buffered result. Web drivers can expose both raw deltas and decoded cumulative text, and update mutable conversation identifiers during a turn. A driver comparison reproduced duplicate snapshots, divergent HTML text and early identifier changes after a disconnect.

## Goals / Non-Goals

- Use the existing Responses encoding and error contract for a bounded, text-only web conversation.
- Keep no authoritative state in a driver object. A local owner retains one immutable confirmed continuation, not a global cache.
- No live transport, enrollment, catalog changes, billing estimates, persistent sessions, images or function calls in this change.

## Decisions

- Reuse the Gemini projector in a text-only configuration that takes the public model without an API grant or project. An injected source receives the latest user text and a frozen prior position. It yields only decoded visible snapshots, one explicit final status and the new position. No driver-specific code or mutable objects cross this boundary.
- Require the normalized full history on subsequent turns. Compare a bounded rolling digest of roles and text with the confirmed prefix. Reject unsupported instructions or history before invoking the source. Never replay previous user messages to rebuild the conversation remotely.
- Serialize turns per conversation, validate access before opening the source and before success, and bind to one profile generation, client access scope, model and session. Close the generator before publishing the terminal. Publish the new context and final event together so a consumer leaving at an earlier yield cannot advance history.
- Bound total duration, idle waits, snapshot count and bytes. Deliver only appended characters; fail if a new snapshot revises previously emitted text. Keep usage unknown when no measurement exists.

## Risks / Trade-offs

- Already published text cannot be retracted. On a changed prefix, fail once and preserve the last completed position. A later turn can retry from the same confirmed prefix.
- The snapshot transport contract still needs a separately validated driver. A completed local projection cannot independently authorize a profile for serving.
