## Why

Saved Grok accounts currently have a retry action which writes the inventory before an operator can see the effect on model mappings. A manual or ambiguous source produces only a review status. An operator needs to distinguish an empty installation from a disabled source, a preserved alias and a real naming collision.

## What Changes

- Add a protected, read-only preview of the account's catalog and the proposed source selection.
- Share the additive mapping rules with provisioning. Show the public models that would be added, retained, disabled, unavailable for the selected account or blocked by a naming conflict.
- Return operator choices for conflicting sources and a new preview for an explicit candidate, without changing source ownership or permissions.

## Capabilities

### Modified Capabilities

- `grok-model-source`: support read-only reconciliation previews for existing Grok accounts.

## Impact

Adds one dashboard POST endpoint. No database migration or changes to client routing are needed for preview. Confirming a selection and the dashboard UI are separate increments.
