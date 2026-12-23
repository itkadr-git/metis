## Why

The development checkout combines providers at different stages. Its inherited onboarding modules also expose future-provider operations even when only Grok serving is selected. Operators need the Codex and Grok build to be testable with a database containing records from the other builds.

## What Changes

- Assemble Codex and Grok alongside the existing general-purpose compatible sources. Omit later provider-specific connectors and their dedicated actions.
- Preserve the shared storage schema, provider identities and existing credentials during upgrades. Keep ordinary Codex client compatibility independent of which subscription providers can serve.
- Keep the backend and client build versions aligned.

## Capabilities

### New Capabilities
- `subscription-release-scope`: scope of operator and serving interfaces of the isolated build.

### Modified Capabilities
- `frontend-architecture`: require full Russian message coverage and interpolation parity across the operator interface.
- `grok-autologin`: align local dispatch and batch conflicts with the installed provider set.
- `autologin-relogin`: ensure deferred records are reachable in the bounded worker queue, preserve timing gates and release cancelled attempts.

## Impact

Server and dashboard packaging, provider-specific routes and model source adapters. No new runtime settings or additional database revisions.
