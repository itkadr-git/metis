# Proposal

## Why

P01 selected the official user-scoped Copilot SDK and P02 added dashboard ownership, but the application has no way to establish that ownership through GitHub. The old device-onboarding contract accepts an arbitrary account key and does not bind the dashboard user or verified GitHub identity.

## What Changes

- Add bounded GitHub device OAuth start, poll, status and cancel operations with process-local flow ownership.
- Require a dashboard user, verify the GitHub user and required organization before persistence, and derive the account key from the verified GitHub ID.
- Preserve the verified GitHub subject, organization, dashboard owner and encrypted user token while refusing cross-user flow access and ownership takeover.
- Keep model serving and SDK sessions outside this increment; add only dashboard-owned OAuth client and organization configuration.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `copilot-auth`: user-bound device onboarding, identity proof and cancellation.
- `subscription-release-scope`: allow Copilot onboarding only; continue excluding model serving.
- `database-migrations`: additive dashboard-owned OAuth configuration.

## Impact

New OAuth client, flow service and router, provider onboarding owner propagation, dashboard configuration migration, OpenSpec and isolated integration tests. No SDK dependency, generation or production change.
