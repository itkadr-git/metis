# Subscription release scope

The shared provider registry describes persisted identities across deployments. This build can operate local OpenAI and Grok profiles. The generic provider table is independent of the executable sign-in queue. Keeping a stored identity, activation or model-source assignment does not register a model for serving.

The local records API, queue positions and worker selection use the supported subset. The underlying registry and deferred queue entries are retained so a subsequent build can still recognize them. A fresh lease from another running attempt still reserves its slot. Only legacy records with an absent provider field inherit OpenAI's profile. An explicit null, invalid or unrecognized value is never an implicit OpenAI identity.

Verify upgrades with an isolated pre-upgrade SQLite backup, compare stored rows and assignments, check foreign keys and integrity, then restore to a separate path. A live rollback requires the matching pre-upgrade database and private storage. See `tests/integration/test_subscription_release_upgrade.py` and `tests/integration/test_subscription_release_scope.py`.
