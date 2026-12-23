## Why

Grok callers that send a transcript without a session identifier lose locality on each turn. Reusing the opening instructions alone would join unrelated work, and advancing a transcript on an abandoned turn would invalidate the caller's next attempt.

## What Changes

- Reuse the bounded transcript matcher for authenticated Grok Responses lacking an explicit identity. Keep its index separate from Codex.
- Stage the matched or fresh window until successful dispatch. Detect a reset on a history miss without recording the transcript or cache identity.

## Impact

`model-source-routing`, the Grok HTTP identity resolver, bounded history index and source result hook. No storage migration or new setting.
