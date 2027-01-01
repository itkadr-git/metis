# Design

## Context

The pool snapshot uses stored Codex status and the access-session gate. A row badge can reflect quota instead. A different count of registered provider identities appears in Accounts. See proposal.md for the conflicting example.

## Goals / Non-Goals

**Goals:** reconcile the two dashboard surfaces; let authorized operators inspect a current group; distinguish a missing decision from a negative one.

**Non-Goals:** changing eligibility, promising success for an arbitrary model or key, merging sign-in history into inventory, refreshing credentials or starting recovery.

## Decisions

- Use the existing pool summary for the dashboard header and the card. Only display the overlap equation when it reconciles. Older snapshots can still show saved and active counts; an unavailable split cannot be inferred from badges.
- Share a pure eligibility predicate between the pool snapshot and account list. Reuse the already decoded access expiry on the latter and expose only a boolean to account writers. Do not copy upstream rejection strings into the client or attach the decision to masked rows.
- Use Codex-scoped `availability` links, separate from the issue union. Honor the live inventory, with an explicit unsupported/empty state. Reuse the issue list's selection and search behavior, and clear the new filter when switching scope or reason.
- Only show account and sign-in actions when their destination is accessible. Existing console warnings are a separate expandable group.

## Risks / Trade-offs

The inventory can change after the snapshot. Show the current matching count and keep the normal freshness indicator. Missing measurements on an old server or insufficient permission cannot select other accounts. Re-entry and credit lookups require explicit selection of a row in a filtered group.
