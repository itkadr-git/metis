# Account backup and restore

A version-1 provider record with an omitted project restores an unassigned project. A project change retires the account's [local model confirmation](../account-providers/spec.md#requirement-provider-model-access-is-scoped-to-the-current-project). Replacing the [Gemini access grant or Google subject](spec.md#requirement-restored-gemini-grants-require-matching-catalog-evidence) also retires confirmation when the project stays the same. A Gemini record with an omitted subject restores a null subject. An email or display name change alone keeps the existing confirmation. The rollback snapshot keeps the synchronization markers in memory so verification failure can restore them together with the original grant and project when the attempt still matches.

A historical export may also lack an [access expiry](spec.md#requirement-restored-provider-access-expiry-belongs-to-the-imported-record). For example, an expired local credential can be replaced by an older document that records no expiry. The resulting expiry is unknown, just as on insertion into an empty store. An explicit expiry in the document continues to apply. Model observations stay local to the target store; Gemini project approval and discovery are separate from the transfer.

## Interpreting a failed import

The [rollback outcome contract](spec.md#requirement-dashboard-distinguishes-rollback-failure-from-completed-rollback) separates two conflicts. A restore writes account and configuration changes before verifying them. If verification fails, the service uses local pre-restore values to undo those writes. A second failure during that step can leave some of the imported values in the database.

For example, importing an older export can clear a pending deletion when it replaces an account's credentials. The local rollback snapshot keeps the deletion timestamp and history choice so a completed rollback can reinstate the original request. These markers are local work and are excluded from the portable export.

The API uses fixed messages to avoid disclosing backup contents. Cached routing and settings can become stale when an import commits only partly, so the dashboard attempts each cache invalidation even if an earlier one failed. A failed import produces no success audit event.

An account export covers account data, provider identities, activations and dashboard settings. A full instance recovery also needs a consistent database snapshot, the matching encryption key, deployment configuration and any separately stored queue state. See the [database guide](../../../docs/database.md#restore-failures).
