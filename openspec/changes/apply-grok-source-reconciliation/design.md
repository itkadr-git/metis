## Context

Grok is one pool. Source IDs occur in API-key assignments and historical logs. The selected source must remain the same database row. A failed plan must not publish a partial inventory or switch the pool.

## Decisions

- Persist the choice as `provider_model_source_bindings(provider_key PRIMARY KEY, source_id REFERENCES model_sources(id) ON DELETE SET NULL)`. No row means the earlier configuration applies. A row with a null source deliberately blocks fallback to another source after deletion. Only a new confirmation changes the choice.
- `POST /api/provider-accounts/grok/auth/sync/apply` accepts only `accountKey`, `sourceId` and `revision` from a ready preview. Reload the live catalog outside the write transaction. Inside a short transaction, serialize source changes and the account observation, compare the account generation, selected owner, source state, last attempt and catalog with the reviewed revision, then write the inventory, choice and missing mappings together. A stale proposal yields `409 grok_preview_changed`; a later fresh preview may be confirmed. Replaying a superseded revision cannot create duplicate rows.
- Ordinary sync continues to handle login and catalog retries. It respects a chosen source and does not resolve an unreviewed manual conflict. Preserve managed-source opt-in and current-grant filtering for adopted IDs. Selecting the pool owner affects all accounts and key access by source ID, not just the account used to refresh models. A different choice needs its own preview and confirmation.
- Audit successful commits with source ID and count only. Never log the catalog, credentials or plan revision. A fresh provider rejection during application must fail closed for the matching grant. Do not treat an interrupted discovery as proof of revocation.

## Verification

Use isolated SQLite and synthetic provider replies. Test API authorization, stale revisions, changed catalogs and grants, concurrent confirmation, rollback, migration round trips, both client catalogs and native and v1 HTTP/WS selection. Verify disabled and deleted owners cannot activate a competing source implicitly.
