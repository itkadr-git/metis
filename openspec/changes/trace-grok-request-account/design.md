## Context

The provider account key can be a subject or an email. Model-source requests have no Codex account ID. Grant ownership is optional, clears on commit and does not convey whether a preferred account was busy.

## Decisions

- Generate a local random 32-character hexadecimal `request_log_ref` per provider row. Backfill existing rows only, keep request logs nullable, and never reconstruct references for old history. A credential refresh keeps the row; deletion and recreation or a new installation receive new references. No log foreign key or provider identifiers in the log. Old writers can omit the nullable field; an unreferenced row is unlabelled until reimport.
- Derive a fixed reason at selection: `rotation`, `preferred`, `preferred_busy`, `preferred_unavailable` or `owner`. Publish the immutable observation to this attempt only after the final grant/ownership checks and before relay open. Failures before that point remain unattributed; provider rejections retain their attempt. Never use a previous request's routing state as evidence.
- Restrict account reference and route reason (including free-text search) to `conversations:read` plus `accounts:write`. Show the same reference on the Grok inventory for matching operators, with a copyable reference in request details. `usageOrigin` records provider counts, a completed estimated settlement, or absence. An estimate is not an observed token count.

## Migration and rollback

Upgrade without rebuilding the log table. Existing request and Codex IDs survive. An old build can write using its original columns. Removing the revision discards the new diagnostics. Test upgrade, old inserts, downgrade, and re-upgrade in an isolated database.
