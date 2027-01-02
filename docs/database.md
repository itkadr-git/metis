# Database

SQLite is the default database backend and needs no configuration. PostgreSQL is optional via `CODEX_LB_DATABASE_URL` (for example `postgresql+asyncpg://codex_lb:codex_lb@127.0.0.1:5432/codex_lb`).

## Data paths

| Environment | Path |
|-------------|------|
| Local / uvx | `~/.codex-lb/` |
| Docker | `/var/lib/codex-lb/` |

Backup this directory to preserve your data (database, encryption key, archives).

## Review Google AI profiles

Compare two recent metadata snapshots from the same organization: the published Google AI bridge registry (`public/registry.json`) and the JSON response to `GET /api/provider-accounts?provider=gemini` from the authenticated Metis dashboard. Supply only metadata, never a browser profile or a credentials export. The dashboard response has no organization identifier, so check the source of each snapshot yourself.

```bash
codex-lb gemini-review --registry public/registry.json --accounts gemini-accounts.json --json
```

Use `--accounts -` to read the dashboard response from standard input. Each UTF-8 JSON document may contain up to 1,000 entries and occupy at most 1 MiB. Omit `--json` for a Russian text report. The command works offline and prints counts and profile numbers.

- `unusable_label`: check the profile label. It cannot be used as an email address.
- `ambiguous`: the address occurs more than once in either snapshot. Review all affected profiles together.
- `unmatched`: no corresponding email was found. Check `accounts_without_email` before creating a new record: some existing accounts may lack a usable address.
- `review_<state>`: one address matched on each side. Verify the owner and respect the stored state, including pauses and retirement. The comparison ignores case and surrounding spaces but preserves dots and plus suffixes.

The [inventory review](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/provider-inventory-review/spec.md) compares metadata only. For a one-time web profile transfer, use the next section. API project and billing checks apply separately to the Gemini API pilot.

## Transfer Gemini Web profiles

Run the [profile importer](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/provider-inventory-review/spec.md#requirement-gemini-web-profile-transfer-is-an-explicit-atomic-operation) on the Metis host with its intended database and current schema. Supply the published `public/registry.json` (or `-` for stdin) and the canonical organization UUID verified independently. The input must contain 1–1,000 unique numbered profiles with plain email labels, up to 1 MiB. Keep browser directories, credentials and private registries out of the input.

```bash
codex-lb gemini-web-import --registry public/registry.json --company-id "$COMPANY_ID" --json
```

Review `newProfiles`, `existing` and `totalAfter`. To write the batch, repeat the command with `--apply` followed by the returned `digest`. This fingerprints the normalized assignments and organization. A repeat skips existing matches. On a conflict, verify the indicated profile numbers and addresses before reviewing the corrected input. Missing numbers stay in Metis. A change records aggregate counts in `gemini_web_profiles_imported`.

Sign in as a preset administrator with full account and conversation read permissions. Open **Accounts → Gemini** with issue filters cleared. In the [Gemini Web list](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/provider-inventory-review/spec.md#requirement-accounts-shows-the-local-gemini-web-inventory-separately), compare the total with `totalAfter`. Search by exact profile number (e.g. `17` or `#17`) or part of an email. Refresh the list after an import. The Gemini tab's API badge counts separate API records.

`GET /api/provider-accounts/gemini-web-profiles` returns [stored metadata](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/provider-inventory-review/spec.md#requirement-imported-gemini-web-profiles-are-independently-readable) with `unverified` for every profile. No API project is required for this transfer.

The dashboard adds `?includeSessions=true` to read a snapshot from the worker serving the page. `sessionsEnabled: false` means this worker has no session registry. With tracking enabled, select a state to filter the list, then search within it. Counts cover the whole inventory. Refresh to see changes. Model access and quota are checked separately.

- `idle` and `busy`: this worker has a confirmed session, either free or handling a turn.
- `missing`: no client is attached here. Check whether the session was handed off to this worker.
- `expired` or `unconfirmed`: the grant expired or Metis cannot confirm the binding. Verify the profile identity and authorization before reconnecting.
- `closing` or `cleanup_failed`: wait for shutdown or investigate the failed client close. A completed close leaves the profile in `missing`.

Include the web inventory in whole-database recovery planning. The account JSON export omits this separate table. A populated inventory blocks schema downgrade; rehearse rollback before applying the first batch.

## Manual Gemini API records

If `POST /api/provider-accounts/onboard` returns HTTP 409 with `gemini_identity_conflict`, check the Gemini account list for the existing email or a [reserved account key](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-api-reconnect-requires-a-specific-existing-generation). The server reserves `gemini-api-` followed by 32 lowercase hex digits. Resolve ownership with the operator before retrying a manual import.

## Connect one Gemini API account in the pilot

The [pilot dialog](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-api-consent-uses-an-explicit-project-and-model) requires an explicit pilot launch. The ordinary server ignores pilot files. Use an isolated, private deployment. Keep the start, callback and polling requests on the same worker. Configure a trusted local HTTPS frontend to preserve the original host and scheme and exclude query strings on `/api/provider-accounts/gemini/auth/callback` from proxy, access and trace logs.

Supply the [private permit](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-enrollment-pilot-configuration-is-private-and-revocable) as a UTF-8 JSON object, up to 16 KiB. Use a read-only mount of the containing directory outside the data directory. Use an absolute path without links. The service user must own the file (mode `0400` or `0600`). The parent must belong to that user or root and deny group and other writes. Prepare these fields through the deployment's secret manager:

- `clientId`, `clientSecret`, `redirectUri`: the deployment's own Google web client and its exact HTTPS callback at the path above. Use a lowercase hostname and omit the default port.
- `operatorId`: the pilot administrator's dashboard user ID. `subject`: the approved owner's case-sensitive Google `sub` claim. Obtain it independently of email labels.
- `project`: Google Cloud project ID. `label`: a distinct display name. `models`: 1–100 unique native model IDs, without `models/` or `gemini/` prefixes. Keep private identifiers out of display names and model IDs.
- `billing`: `free_tier` or `paid_api` as verified by the operator. `expiresAt`: an integer Unix timestamp in seconds within the next 24 hours.
- `egress`: `default_pool` for an explicitly configured proxy pool, or `direct` only when explicitly approved, global routing is disabled and no account binding is active. A missing required route blocks sign-in.
- `allowReconnect` (optional boolean, default `false`): allow the designated administrator to renew a Gemini account for the approved subject and project when sign-in expires.

Run `python -m app.gemini_pilot check --config /run/metis-pilot/approval.json` as the service user. This offline check reports the declared billing mode and model count. Check Google permissions and network reachability separately. To withdraw approval, remove the file from the mounted directory. A change, replacement or expiration invalidates the permit at the next check. Use a fresh pilot process to authorize a replacement. Revoking the permit stops pending enrollments; manage existing grants separately.

For an approved private run, prepare a separate, current SQLite installation with its own local password administrator in the preset admin role. Use a service-owned `0700` directory named `gemini-pilot` containing `store.db` and its private `encryption.key`. Keep the permit outside this directory. Use the standard authentication and encryption fingerprint policies, single-worker defaults and loopback proxy trust. Disable automatic migrations, metrics, tracing and sign-in connectors.

Run the [local preflight](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-pilot-verifies-local-operator-eligibility-before-launch) as the service user with the intended launch settings:

```bash
CODEX_LB_DATA_DIR=/var/lib/gemini-pilot CODEX_LB_DATABASE_MIGRATE_ON_STARTUP=false \
  python -m app.gemini_pilot preflight --config /run/metis-pilot/approval.json
```

`local_checks_passed` means the permit, launch settings, file metadata and named administrator passed the local checks. If the check reports an operator problem, verify the approved administrator is active, has a local password and has completed any required password change. Under emergency-only sign-in that same account must be designated for emergency access and have a configured second factor. A policy error calls for checking the isolated installation's saved dashboard settings.

For an approved launch, replace `preflight` with `serve` in the same command. It repeats the checks. Verify the actual dashboard sign-in, Google permissions, network route, model catalog and billing approval separately.

The pilot listens on `127.0.0.1:2456` inside its network namespace. Use a private HTTPS endpoint in that namespace. Keep the pilot off public networks.

1. Sign in to the HTTPS dashboard as the designated preset administrator. In **Accounts**, choose **Add provider account** → **Gemini API**.
2. Select a Google Cloud project and model. Review the declared API billing mode. Google AI subscriptions and API charges are separate. Changing either selection resets consent.
3. Confirm the catalog check, continue and open Google. Have the approved owner sign in there, then return to the original tab within ten minutes. Refresh the project list if the selection expires or permissions change.
4. Check the saved account in the provider list. This step reads the model catalog and saves the verified account. Client key assignment and a live generation test are separate steps. If the connection drops during confirmation, check the list before starting over.

### Renew an expired Gemini sign-in

With `allowReconnect: true` in a current [renewal permit](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-pilot-renewal-targets-one-expired-enrollment), open **Accounts → Gemini**. Use the sign-in action on the existing row that requests another login. Choose its approved project and model, check the API billing mode, confirm renewal and sign in to Google as the same owner. Return to the original tab to check the outcome.

Renewal updates the saved grant and model inventory together and keeps the account history. Check the row's setup and grant any needed temporary client visibility again. If the reply is lost, reload the account list before retrying. **Add** is for a new identity; it refuses an existing owner. A working or paused row is ineligible for this action.

### Prepare the selected Gemini source in the private pilot

After the account is saved, the [Gemini API dialog](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-dashboard-separates-saved-accounts-from-model-setup) shows the project label, API billing mode and public model name. Review them and choose **Set up source** within five minutes, or choose **Finish without setup** to keep only the enrollment. **Source configured** confirms the mapping. Client access and generation require separate checks.

If setup is refused, correct the reported problem and choose **Refresh details** when offered. Review the settings again and confirm explicitly. A refresh does not extend the five-minute window. Closing the dialog discards the preview; it cannot undo a submitted change.

If the confirmation reply is lost, close the dialog and check the **State** column under **Provider accounts**. Reload the page if needed. The [Gemini pilot summary](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-pilot-account-rows-report-current-project-setup) shows the project label, declared API billing mode and configured project models confirmed for this account. **Source not configured** means there is no matching setup. Follow any status about account access, catalog, disabled settings or mapping conflicts before retrying. The summary requires a current administrator session and permit. Check client key access separately.

After a successful poll, an HTTPS dashboard client on the same worker can request [separate source preparation](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/model-source-routing/spec.md#requirement-gemini-pilot-source-preparation-requires-a-separate-confirmation). Use the same signed-in administrator session within five minutes. Keep both references in memory and out of logs. The following requests use the `/api/provider-accounts/gemini/auth` prefix.

1. `POST /source/preview` with the original poll body `{"flowId":"<flow reference>"}`. Review `label`, `billing` and the public `model` (`gemini/<slug>`). Each preview replaces the previous confirmation `ref`.
2. Only after explicit confirmation, `POST /source/confirm` with `{"ref":"<preview reference>","confirmed":true}`. A successful response contains `status: prepared` and the public `model`. A new mapping supports streaming text. This local action makes no Google requests and grants no client or billing access.

For `gemini_source_assigned`, review the existing client assignments before expanding the source. For `gemini_source_disabled` or `gemini_source_conflict`, review the existing mapping and its operator settings. For `gemini_model_unavailable` or `gemini_api_not_approved`, check the stored grant, project permit and inventory. After a refused confirmation, obtain a fresh preview if the offer is current. A new sign-in, worker restart or `gemini_source_offer_expired` requires reviewing the saved account separately. Do not repeat enrollment to recover a missing confirmation.

### Check one client's private Gemini catalog

Use the [temporary catalog grant](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/model-source-routing/spec.md#requirement-gemini-pilot-catalog-access-is-a-separate-one-model-decision) on the same single-worker HTTPS pilot. Use the designated administrator session with API key read and assignment permissions. The dashboard API takes the existing client key's UUID, the enrolled account's server-issued `accountKey` from the account list and the exact configured public name. Keep the bearer credential on the client.

In **Accounts → Gemini**, open [**Client catalog**](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-pilot-administrators-manage-catalog-visibility-from-the-account-row) on an active, configured account:

1. Choose an existing API key by name and ID suffix, then a configured model. Select **Review selection**. Check the client, project label, API billing mode and public name. Choose **Show model to client** within five minutes.
2. With the selected client, check `GET /api/gemini-pilot/v1/models`. Visibility lasts at most 15 minutes. This leaves ordinary key assignments intact. Generation and spending require separate approval.
3. To stop sharing, reopen **Client catalog** if needed, select the same key and choose **Revoke access → Confirm revocation**. This clears the key's pilot access or pending review across projects. A model selection is unnecessary. Verify an empty list in the client.

Closing the dialog discards the local review but does not withdraw a grant. If a reply is lost, check the private list from the client before taking further action. Reopen the dialog to revoke by key if needed.

The equivalent administrative POST requests use the `/api/provider-accounts/gemini/auth/access` prefix:

1. `/preview` with `{"apiKeyId":"<key UUID>","accountKey":"<enrolled account key>","model":"gemini/<slug>"}`. Review the project label, declared API billing mode and public name. A new preview replaces the previous reference for this key in this session.
2. `/confirm` with `{"ref":"<preview reference>","confirmed":true}` within five minutes. `granted` permits discovery for at most 15 minutes, bounded by the administrator session, key, account and pilot permit. Revoke a current grant before changing the model.
3. Have the client request `GET /api/gemini-pilot/v1/models` using its normal bearer credential. The [private list](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/model-source-routing/spec.md#requirement-private-gemini-discovery-rechecks-current-authority) contains the selected model or an empty `data` array. The check is local and rechecks the bearer and saved policy without resetting key limits. It neither sends a generation request nor approves API charges.
4. `/revoke` with `{"apiKeyId":"<key UUID>","confirmed":true}` clears a pending preview or active grant. Verify an empty list with the same client. Worker shutdown also clears temporary decisions.

For `gemini_catalog_access_unavailable`, verify the current account and mapping, key restrictions, existing grants and permit. A source-restricted key must already allow the project source. A monetary limit requires configured text prices. The pilot has room for 64 pending and active decisions combined. Keep the same worker and session for preview and confirmation.

### After rotating a Gemini client key

Review and grant temporary catalog visibility again for the replacement key. For an independently approved internal Gemini integration, start a fresh conversation and repeat the image checks you need (reading, generation or editing). [Key rotation](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/model-source-routing/spec.md#requirement-gemini-turns-belong-to-one-client-key-generation) invalidates earlier signed tool steps. If an in-flight turn reports `gemini_access_changed`, check its usage record before retrying: a completed debit still counts.

### Check the catalog of a saved Gemini account

In the private HTTPS pilot, open **Accounts → Gemini** and choose **[Check catalog](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-pilot-administrators-can-refresh-a-saved-model-catalog)** on the active account. This requests model metadata using the current Google authorization and the approved project. The count covers models permitted for this account. The row lists only models with an enabled, compatible mapping. Check the client's temporary visibility separately.

After restoring project permissions, run the check once and review the refreshed row. If the reply was lost, reload the account list before deciding whether to check again. For an expired or rejected authorization, follow the sign-in action instead.

The pilot action sends `POST /api/provider-accounts/gemini/auth/catalog/refresh` with the selected row's `accountKey`, `geminiSetup.refreshRef` as `ref` and `confirmed: true`. Use a fresh list from the same signed-in session and worker. The result reports `status: checked` and `permittedModels`, including zero. Keep the reference in memory only.

### Troubleshoot Gemini enrollment

For [catalog refusals on a saved account](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-catalog-refusals-identify-the-recovery-action), open **Accounts → Gemini → Needs attention**:

- **Google rejected authorization:** check the sign-in group. Use the existing row to renew access when the pilot administrator has permission to reconnect that owner.
- **Google denied project access:** check the model setup group. Verify the owner's permissions on the selected project and enable the Gemini API there. After a successful authorized catalog refresh, check the project models and the client's private catalog again. If the temporary grant was cleared, review and confirm visibility again.

Opening the account list reads the saved result. A temporary service failure alone preserves the previously confirmed inventory.

Use the [recovery message](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-providers/spec.md#requirement-gemini-enrollment-failures-identify-the-recovery-action) to choose the next step. Refreshing the project list clears the previous selection and consent.

- **Metis session:** sign in to the dashboard again and verify the designated administrator's permissions. **Google authorization:** verify the approved owner and consent scopes.
- **Route:** check the approved connection method and default proxy pool. **Project access:** verify the project's Gemini API enablement and permissions. If a model is unavailable, choose an approved model supported by that project.
- **Project quota:** check the project's quota in Google Cloud. **Too many requests:** wait before retrying. Neither case requires a billing change in Metis.

## Provider projects after restore

If an import changes or clears an account's project, refresh its model inventory before using the new project. A legacy backup without a project clears a previously stored project. The [restore contract](../openspec/specs/account-backup-restore/spec.md#requirement-restored-projects-require-their-own-local-model-confirmation) explains when local model confirmations expire.

A version-1 backup that omits the [access expiry](../openspec/specs/account-backup-restore/spec.md#requirement-restored-provider-access-expiry-belongs-to-the-imported-record) clears the previous expiry for that identity. Treat the expiry as unknown. For a Gemini account transferred to a new instance, confirm project access and refresh the model catalog on the destination.

If the [Google subject for Gemini](https://github.com/itkadr-git/metis/blob/feature/metis-1.31.0/openspec/specs/account-backup-restore/spec.md#requirement-restored-gemini-grants-require-matching-catalog-evidence) changes or disappears, verify the owner and refresh the model catalog. This also applies when an older document omits `identity_subject`. Changing just the email or display name keeps the current catalog confirmation.

## Restore failures

When `POST /api/backup/restore` returns HTTP 409, check the error code:

- `backup_key_mismatch`: use the encryption key that belongs to the backup. The import stopped before writing.
- `backup_restore_failed`: the import failed and the service rolled back its changes.
- `backup_rollback_failed`: the rollback also failed. Pause writes, inspect account states and dashboard settings, and compare them with a consistent pre-restore snapshot before retrying. If needed, recover the database together with its original encryption key, deployment configuration and separate queue state.

See the [account backup and restore contract](../openspec/specs/account-backup-restore/context.md#interpreting-a-failed-import) for the scope of the export.

## Reclaiming SQLite file space

Retention deletes make SQLite pages reusable but do not necessarily shrink the
database file. Dry-run requires a checkpointed database with no pending WAL
data. For a reliable result, stop every codex-lb replica first, then inspect
the potential saving:

```bash
codex-lb-db compact --dry-run
```

To compact, stop every codex-lb replica that uses the database and maintain
exclusive control of the database directory until compaction finishes. Prevent
other processes from renaming or replacing the database entry during that
time. Then run:

```bash
codex-lb-db compact --execute --confirm-stopped
```

The command builds and verifies a same-directory replacement while preserving
the original at the reported `pre-compact` backup path. The live database path
is atomically replaced only after that backup link is durable. Keep the backup until
codex-lb starts successfully and `codex-lb-db check` passes. The command is
SQLite-file only; use PostgreSQL-native maintenance for PostgreSQL deployments.

If post-compaction validation fails, stop every replica again, move the current
database aside, then restore the reported backup and any preserved sidecars:

```bash
db=/var/lib/codex-lb/store.db
backup=/var/lib/codex-lb/store.pre-compact-YYYYMMDDTHHMMSSZ.db
failed="${db}.failed-$(date -u +%Y%m%dT%H%M%SZ)"

mv "$db" "$failed"
for suffix in -wal -shm -journal; do
  if [ -e "${db}${suffix}" ] || [ -L "${db}${suffix}" ]; then
    mv "${db}${suffix}" "${failed}${suffix}"
  fi
done

mv "$backup" "$db"
for suffix in -wal -shm -journal; do
  if [ -e "${backup}${suffix}" ] || [ -L "${backup}${suffix}" ]; then
    mv "${backup}${suffix}" "${db}${suffix}"
  fi
done
```

Compaction and `python -m app.db.recover --replace` share the
`store.db.compact.lock` marker. An interrupted operation can leave it behind.
Use the recorded PID as a clue and verify that all replicas are stopped and no
SQLite maintenance is active. Only then remove the marker manually and retry.

Safe compaction execution is currently unavailable on Windows because the tool
cannot provide the required directory-entry durability guarantee there.

## PostgreSQL via Docker Compose

The Docker Compose `postgres` profile uses the Postgres 18 image and mounts the named data volume at
`/var/lib/postgresql`, the parent of the image's versioned `PGDATA` directory. The `postgres` and
`postgres-upgrade` profiles live in the root
[`docker-compose.yml`](https://github.com/Soju06/codex-lb/blob/main/docker-compose.yml)
(`docker-compose.prod.yml` only defines the `server` service, for external PostgreSQL).

## PostgreSQL 19 Compose volume recovery

If Compose detects `19/docker/PG_VERSION`, it stops before PostgreSQL 18 can open an older cluster or initialize an
empty one. The presence of an `18/docker` cluster does not establish which cluster contains the latest writes.

1. Stop all writers to the database and preserve a full backup of the named volume, including both cluster directories.
2. Use a PostgreSQL 19 image on an isolated copy of the volume to inspect the 19 cluster and export any data you need.
   Do not run the PostgreSQL 18 upgrade helper against this volume.
3. Recover into a separate volume. If a verified PostgreSQL 18 backup contains all required data, restore it. If
   PostgreSQL 19 has required writes, plan a logical export and restore into a fresh PostgreSQL 18 cluster and verify
   schema, data and application compatibility before switching. PostgreSQL does not support an in-place major downgrade.
4. Keep the original volume until you have verified the recovered database, including the expected accounts and API keys.

*Spec: [deployment-installation](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/deployment-installation)*

## Upgrading Postgres 16 → 18

Existing Postgres 16 compose volumes must be upgraded before the Postgres 18 container starts:

```bash
docker compose --profile postgres stop postgres
docker run --rm -v codex-lb-postgres-data:/var/lib/postgresql -v "$PWD:/backup" alpine \
  tar -C /var/lib/postgresql -czf /backup/codex-lb-postgres-data-before-pg18.tgz .
docker compose --profile postgres-upgrade run --rm postgres-upgrade
docker compose --profile postgres up -d postgres
```

The `postgres-upgrade` profile runs `pg_upgrade` in one-shot mode against the same named volume and exits after the
data directory has been upgraded to the Postgres 18 layout. Because that helper mounts and rewrites the operator's
database volume, Compose pins the helper image by digest; refresh and review the digest deliberately when changing the
helper image tag. Keep the backup until the application has started and `codex-lb-db check` succeeds against the
upgraded database.

The normal `postgres` service refuses to start when it detects the old root-level `PG_VERSION` file from a pre-18
Compose volume. If that guard fires, run the `postgres-upgrade` profile above before starting Postgres again.
It also refuses nested `/var/lib/postgresql/data` directories that still report a pre-18 major version, because those
layouts need an explicit pg_upgrade before the Postgres 18 container can safely open them.

## Recovering an image rollback with an unknown revision

If startup reports a revision unknown to the image, first deploy a matching or newer image. An older image cannot infer compatibility from the revision label.

Stamping changes migration metadata only. It does not undo schema changes, restore data or cancel database transactions. Even additive changes can break old readers or writes through new constraints and defaults.

Use a metadata-only stamp for an image rollback only after these checks:

1. Stop application writers and migration jobs. Confirm their database transactions have ended, including server-side queries from an interrupted deployment. Stopping a container alone is not proof.
2. Preserve a consistent, recoverable backup of the current database, its encryption key and required data files. Record the current image, database target and recorded revisions. Do not replace newer writes with an old backup.
3. On a disposable copy, verify that the rollback image can read and write the existing schema and data. Review every intervening schema and data migration, including incomplete backfills. If compatibility is unknown or incompatible, keep the matching image or plan a reviewed downgrade using the required migration scripts.
4. Select the exact revision expected by the rollback image. Use a build containing both the recorded and target revisions. The old build cannot stamp an unknown current revision; do not delete or purge migration metadata to bypass that error.
5. Only after those checks, run `python -m app.db.migrate stamp <revision>` in that migration-capable build, replacing `<revision>` with the verified target. Keep the same explicit database configuration. Do not use the newer build's `head`, which can name a different revision.
6. Keep traffic stopped. Run `python -m app.db.migrate current` and `python -m app.db.migrate check` from the rollback image against the same database. Confirm the recorded revision. If the physical schema retains newer objects, `check` exits nonzero with `schema_drift_detected`. Compare every diff with the rehearsal. Stop if any diff is unexpected or if compatibility remains uncertain.
7. If every difference is expected and was accepted during rehearsal, set `CODEX_LB_DATABASE_MIGRATIONS_FAIL_FAST=false` only on the rollback image and record the temporary override. It relaxes the startup guard for migration failures as well as drift. Verify that startup and the rehearsed reads and writes succeed before resuming traffic. Restore the default when a matching image is redeployed after verifying schema alignment. Use a reviewed physical downgrade if retaining the drift is unacceptable.

For example, a newer image may add a nullable column that the rollback image ignores. The column appears in the drift output even when reads and writes pass. A removed column or an unfinished backfill required by the older release rules out a metadata-only rollback.

---

## Advisory migration measurements

Developers can measure selected Alembic revisions with deterministic synthetic accounts and request logs on an empty, owned PostgreSQL database. The explicitly invoked benchmark produces JSON and Markdown reports; durations do not determine pass or fail. Follow the [benchmark guide](https://github.com/Soju06/codex-lb/blob/main/openspec/specs/migration-benchmark/context.md) for target isolation, fixture parameters and transaction limits.

*Specs: [database-backends](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/database-backends) · [database-migrations](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/database-migrations) · [migration-benchmark](https://github.com/Soju06/codex-lb/tree/main/openspec/specs/migration-benchmark)*
