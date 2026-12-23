## Context

The account row and device sign-in recovery share GrokSourceSetupControls. The server can preview by account and optional source and accepts only an account key, source ID and revision for confirmation.

## Decisions

- Open the same review from either control. Preview only on a user action. Discard a cancelled or superseded preview. Never offer an old confirmation while a new candidate loads.
- Distinguish the saved owner from the proposed one, including duplicate display names. Show public model groups and explain that selecting the pool source affects all Grok accounts, while client keys retain their own assignments.
- Keep disabled, invalid, ambiguous and incomplete proposals non-actionable. Require a specific, enabled candidate when choosing between sources. A create proposal can have no existing candidates.
- On a conflict or uncertain result discard the revision, refresh dependent account and model lists, and require a new preview and confirmation. Show only localized allowlisted errors. Closing the preview is read-only. Prevent double submission while applying.
- Preserve the ordinary post-login transition to key access when the updated source becomes available. Do not assign a key as part of source selection.

## Verification

Exercise public UI actions with mocked HTTP and the Russian production build against a disposable local API with synthetic provider responses, including narrow and wide layouts.
