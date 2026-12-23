## Why

The shared source filter can erase a client's explicit tool prohibition or turn a forced tool into a provider default. On Grok, the caller's choice must survive capability filtering, including when a search tool is removed. Operators also need to identify changes to the effective tool schema during cache comparisons without collecting its text.

## What Changes

- Preserve `tool_choice: none` on both Grok Responses routes and prevent disabled calls from reaching clients.
- Reject unavailable forced choices and empty permitted sets before admission. Preserve ordinary source behavior.
- Compare effective tool declarations within an isolated conversation and expose only a bounded change classification, independently of the cache key and account selection.

## Impact

`model-source-routing`, Grok tool validation, Responses projection and successful dispatch observation. No new settings or storage migration.
