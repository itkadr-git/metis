## Why

The account list and the post-login recovery view still call the immediate sync endpoint. Operators cannot inspect the existing mappings or choose which manual source should own the Grok pool from the panel.

## What Changes

- Use the existing catalog preview and conditional apply endpoints for operator-triggered synchronization from both entry points.
- Show the current and proposed owner, pool-wide effect, mapping changes and safe recovery actions. Require a fresh decision after conflicts or failed writes.
- Keep client key assignment a separate confirmation.

## Capabilities

### Modified Capabilities

- `grok-auth`: review and confirm Grok sync in the provider account UI.

## Impact

Dashboard controls, validation, localized messages and integration coverage. The service contracts are defined in `grok-model-source`.
