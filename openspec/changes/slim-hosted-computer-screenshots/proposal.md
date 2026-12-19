## Why

Hosted `computer_call_output` screenshots remain unslimmable. They can exceed both compact and WebSocket response.create wire budgets, leaving an image-heavy thread unable to continue.

## What Changes

- Replace already-observed hosted screenshot data URLs with a bounded schema-valid 1x1 PNG placeholder.
- Preserve the `computer_call_output`, `call_id`, and computer-call pairing.
- Apply the transformation during compaction and on both historical and recent hosted tool outputs in WebSocket preparation.
- Keep current user-supplied images unchanged.
