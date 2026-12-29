# Design

## Context

The regular CLI loads `app.main:app`. The existing Gemini API pilot accepts explicit deployment policies at the app factory. The work here is for a single privately approved owner and a single worker.

## Goals / Non-Goals

Provide a local preflight and a separate loopback launch path. Reuse the same preset administrator checks, signed identity, pilot routes, transaction and catalog reader. Source assignment, subscription credentials, reconnect, public launch and proof of model generation stay outside this step.

## Decisions

- Use an explicit operator command and a time-limited, private POSIX authorization document on a local secrets mount. Do not add a setting to the regular server. Accept a path only; the check prints the declared billing mode and model count. Bind to the first file identity and contents. Invalidate the assembly permanently on observed change, loss of access or expiry. Require a new assembly for rotation.
- Authorize a single dashboard user ID and a case-sensitive Google subject. Validate display values, native model slugs and the HTTPS callback before offering a choice. Reject duplicate fields and unrecognized or unsafe configuration with a fixed message. Keep the existing UI and the verified subject check independent of the file format.
- Resolve bootstrap egress on demand against the current database before exchange. `default_pool` requires a working default pool. Explicit `direct` requires a successful policy read with global proxy routing off and no active account bindings. Fail closed on missing policy or resolution errors. Pin the resolved path across the exchange and discovery; recheck it before catalog pages and the final transaction. Recheck approval following asynchronous waits.

## Risks / Trade-offs

- File checks run only for the bounded pilot. Use a private local directory mounted read-only and rotate by replacing the file in that directory. The credential stays in worker memory for this assembly's lifetime. Revocation stops subsequent checks, not a completed enrollment.
- Loopback hosting requires an approved HTTPS frontend that preserves the origin, suppresses callback queries in logs and pins one worker. The server requires a pre-initialized local pilot database, encryption key and active password administrator; it refuses first-run bootstrap and startup migrations. An offline check cannot certify Google ownership, billing or route availability.
