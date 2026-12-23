# Surface account recovery actions

## Why

The pool summary reports reauthentication counts without explaining which records the internal sign-in can recover, which are waiting or stopped, and which lack saved credentials. A provider account can also remain locally active while its catalog discovery has already rejected the grant, leaving the operator without a useful next action.

## What Changes

- Add backend-derived ChatGPT auto-relogin coverage: ready, pending, stopped and missing/incomplete credentials.
- Report Grok reauthentication when either the stored lifecycle or the latest catalog attempt rejects the current grant.
- Render the reasons and safe next actions on the pool summary with links to accounts and the existing autologin panel.

## Capabilities

### Modified Capabilities

- `frontend-architecture`: pool attention cards expose actionable recovery state without secrets.

## Impact

Dashboard pool schema/service/repository, auto-relogin coverage projection, pool card, localization and focused tests. No new endpoints, credentials, dependencies or settings.
